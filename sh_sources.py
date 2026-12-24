"""Interchangeable activity source: Garmin Connect Personal API (read-only).
The original Runalyze client stays in SparingHorse.py. This adapter normalizes
Garmin data into that app's existing storage contract, not Garmin training load.
"""
import io
import json
import math
import os
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError

BASE = "https://personal.connectapi.garmin.com"
TOKEN = "/personalapitoken-service/personal-api/personal-api-key/token"
MAX_FILE = 20 * 1024 * 1024


class SourceError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def number(value):
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def trimp(duration, hr, resting, maximum, coefficients):
    """Banister TRIMP, average HR approximation, NOT Garmin exercise load."""
    duration, hr, resting, maximum = map(number, (duration, hr, resting, maximum))
    if None in (duration, hr, resting, maximum) or duration <= 0 or not 0 < resting < maximum or not resting <= hr <= maximum:
        return None
    k, b = coefficients
    reserve = (hr - resting) / (maximum - resting)
    return round(duration / 60 * reserve * k * math.exp(b * reserve), 2)


def normalized_activity(row, resting, maximum, coefficients):
    kind = row.get("activityType") or {}
    name = kind.get("typeKey") or kind.get("key") or "unknown"
    aid = int(row["activityId"])
    dt = row.get("startTimeLocal")
    if not dt:
        raise SourceError("Garmin activity is missing its local start time")
    try:
        dt = datetime.fromisoformat(dt).isoformat()
    except ValueError:
        raise SourceError("Garmin activity has an invalid local start time") from None
    duration = number(row.get("movingDuration"))
    if not duration:
        duration = number(row.get("duration"))
    distance = number(row.get("distance"))
    hr = number(row.get("averageHR"))
    gap = number(row.get("avgGradeAdjustedSpeed"))
    return dict(id=aid, date_time=dt, sport={"name": name.replace("_", " "), "id": kind.get("typeId")},
                distance=distance / 1000 if distance is not None else None, duration=duration,
                elapsed_time=number(row.get("elapsedDuration")), hr_avg=hr,
                hr_max=number(row.get("maxHR")), trimp=trimp(duration, hr, resting, maximum, coefficients),
                fit_training_effect=number(row.get("aerobicTrainingEffect")),
                gap=gap * 3.6 if gap else None, title=row.get("activityName"),
                elevation_up=number(row.get("elevationGain")),
                cadence=number(row.get("averageRunningCadenceInStepsPerMinute")),
                groundcontact=number(row.get("avgGroundContactTime")),
                vertical_oscillation=(number(row.get("avgVerticalOscillation")) or 0) * 10 or None,
                _source="garmin", _trimp_method="banister_average_hr")


def unpack_fit(data):
    if data[8:12] == b".FIT":
        return data
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = [x for x in archive.infolist() if x.filename.lower().endswith(".fit")]
            if len(members) != 1 or members[0].file_size > MAX_FILE:
                raise SourceError("Garmin archive has no single supported FIT file")
            return archive.read(members[0])
    except zipfile.BadZipFile:
        raise SourceError("Garmin returned an unsupported activity file") from None


def fit_streams(data):
    import fitdecode
    streams = {k: [] for k in ("time", "distance", "heart_rate", "cadence", "elevation_original",
                               "latitude", "longitude", "ground_contact_time", "vertical_oscillation")}
    start = None
    with fitdecode.FitReader(io.BytesIO(data)) as reader:
        for frame in reader:
            if frame.frame_type != fitdecode.FIT_FRAME_DATA or frame.name != "record":
                continue
            fields = {f.name: f.value for f in frame.fields}
            stamp, distance = fields.get("timestamp"), number(fields.get("distance"))
            if stamp is None or distance is None:
                continue
            lat, lon = fields.get("position_lat"), fields.get("position_long")
            start = start or stamp
            elapsed = (stamp - start).total_seconds()
            if streams["time"] and (elapsed <= streams["time"][-1] or distance / 1000 < streams["distance"][-1]):
                continue
            vals = (elapsed, distance / 1000, fields.get("heart_rate"), fields.get("cadence"),
                    fields.get("enhanced_altitude", fields.get("altitude")),
                    lat * 180 / 2**31 if lat is not None else None,
                    lon * 180 / 2**31 if lon is not None else None,
                    fields.get("stance_time"), fields.get("vertical_oscillation"))
            for k, v in zip(streams, vals):
                streams[k].append(v)
    return streams if streams["time"] else {}


class GarminSource:
    name = "garmin"
    def __init__(self, key, *, request=None):
        self.key = key
        self._token = None
        self._until = 0
        self._lock = threading.Lock()
        self._request = request or self._network
        self._zones = None

    def _network(self, path, headers, method="GET", params=None, binary=False):
        url = BASE + path + ("?" + urlencode(params, doseq=True) if params else "")
        for attempt in range(3):
            try:
                req = Request(url, headers={**headers, "Accept": "*/*", "User-Agent": "SparingHorse-Garmin/1"}, method=method)
                with build_opener(NoRedirect()).open(req, timeout=30) as resp:
                    if resp.status == 204:
                        return None
                    data = resp.read(MAX_FILE + 1)
                    if len(data) > MAX_FILE:
                        raise SourceError("Garmin response exceeded size limit")
                    return data if binary else data.decode("utf-8")
            except HTTPError as exc:
                if exc.code in (429, 502, 503, 504) and attempt < 2:
                    try:
                        delay = float(exc.headers.get("Retry-After", "5"))
                    except ValueError:
                        delay = 5
                    time.sleep(max(1, min(30, delay)))
                    continue
                raise SourceError(f"Garmin HTTP {exc.code} on {path.split('/')[1]}") from None
            except (URLError, TimeoutError):
                raise SourceError("Garmin network request failed") from None

    def _access(self):
        with self._lock:
            if not self.key:
                raise SourceError("GARMIN_API_KEY is not configured")
            if self._token and time.monotonic() < self._until:
                return self._token
            raw = self._request(TOKEN, {"Authorization": "ApiKey " + self.key}, method="POST")
            if not raw:
                raise SourceError("Garmin token response was empty")
            try:
                obj = json.loads(raw)
                token = obj if isinstance(obj, str) else obj.get("access_token") or obj.get("accessToken")
            except (ValueError, AttributeError):
                token = raw.strip()
            if not isinstance(token, str) or not token or any(x.isspace() for x in token):
                raise SourceError("Garmin token response was invalid")
            self._token, self._until = token, time.monotonic() + 23 * 3600
            return token

    def get(self, path, params=None, binary=False):
        for attempt in range(2):
            token = self._access()
            try:
                raw = self._request(path, {"Authorization": "Bearer " + token}, params=params, binary=binary)
            except SourceError as e:
                if attempt == 0 and "HTTP 401" in str(e):
                    with self._lock:
                        self._until = 0
                    continue
                raise
            try:
                return raw if binary or raw is None else json.loads(raw)
            except ValueError:
                raise SourceError("Garmin returned invalid JSON") from None

    def hr_parameters(self):
        # Fixed HR envelope across historical runs; explicit settings override Garmin's current zones.
        resting = number(os.environ.get("SH_GARMIN_REST_HR"))
        maximum = number(os.environ.get("SH_GARMIN_MAX_HR"))
        if resting is None or maximum is None:
            if self._zones is None:
                self._zones = self.get("/biometric-service/heartRateZones/v2", {"generateDefaults": "false"}) or []
            zones = next((z for z in self._zones if str(z.get("sport", "")).lower() == "running"), None)
            zones = zones or next((z for z in self._zones if z.get("maxHeartRateUsed") and z.get("restingHeartRateUsed")), {})
            resting = resting if resting is not None else number(zones.get("restingHeartRateUsed"))
            maximum = maximum if maximum is not None else number(zones.get("maxHeartRateUsed"))
        coeff = {"male": (0.64, 1.92), "female": (0.86, 1.67)}.get(os.environ.get("SH_GARMIN_TRIMP_MODEL", "").lower())
        if not coeff or resting is None or maximum is None or not 0 < resting < maximum:
            raise SourceError("Set SH_GARMIN_TRIMP_MODEL (male/female) and valid Garmin resting/max HR in zones or SH_GARMIN_REST_HR / SH_GARMIN_MAX_HR")
        return resting, maximum, coeff

    def activities_page(self, page):
        params = self.hr_parameters()
        rows = self.get("/activitylist-service/activities/search/activities",
                        {"start": (page - 1) * 100, "limit": 100})
        if rows is None:
            return []
        if not isinstance(rows, list):
            raise SourceError("Unexpected Garmin activity list")
        # Multisport parents duplicate the constituent workouts; retain only children.
        # If a whole page is parents, preserve pagination via an explicit error rather than stop silently.
        result = [normalized_activity(r, *params) for r in rows if not r.get("isParent")]
        if rows and not result:
            raise SourceError("Garmin returned a page containing only multisport parents")
        return result

    def vo2_history(self, start, end):
        rows = self.get(f"/metrics-service/metrics/maxmet/daily/{start}/{end}", {"sport": "RUNNING"}) or []
        out = {}
        for row in rows:
            v = row.get("generic") or {}
            day = v.get("calendarDate")
            val = number(v.get("vo2MaxPreciseValue") or v.get("vo2MaxValue"))
            if day and val and val > 0:
                out[day] = val
        return out

    def fit(self, aid):
        data = self.get(f"/download-service/files/activity/{int(aid)}", binary=True)
        return unpack_fit(data) if data else None

    def activity_details(self, aid, include_streams=True):
        info = self.get(f"/activity-service/activity/{int(aid)}") or {}
        summary = info.get("summaryDTO") or {}
        result = {"average_heart_rate": summary.get("averageHR")}
        if include_streams:
            fit = self.fit(aid)
            result["streams"] = fit_streams(fit) if fit else {}
        return result

    def wellness(self, start, end):
        """Yield (marker, day, value); missing values are never invented."""
        cursor, finish = datetime.fromisoformat(start).date(), datetime.fromisoformat(end).date()
        while cursor <= finish:
            last = min(finish, cursor + timedelta(days=27))
            a, b = cursor.isoformat(), last.isoformat()
            for path, wrapper, fields, params in (
                (f"/hrv-service/hrv/daily/{a}/{b}", "hrvSummaries", {"hrv": ("lastNightAvg", 1)}, None),
                ("/sleep-service/sleep/dailySleepSummariesByDate", None,
                 {"sleep_duration": ("sleepTimeSeconds", 3600), "sleep_deep": ("deepSleepSeconds", 60), "sleep_rem": ("remSleepSeconds", 60)},
                 {"startDate": a, "endDate": b}),
                (f"/weight-service/weight/all/{a}/{b}", "dateWeightList", {"weight": ("weight", 1000)}, None),
            ):
                try:
                    rows = self.get(path, params) or []
                except SourceError:
                    # Optional fields/endpoints may not be available on every watch.
                    continue
                if isinstance(rows, dict):
                    rows = rows.get(wrapper, []) if wrapper else []
                for item in rows:
                    day = item.get("calendarDate") or item.get("date")
                    for marker, (field, scale) in fields.items():
                        val = number(item.get(field))
                        if day and val is not None and val > 0:
                            yield marker, day[:10], val / scale
            # V2 contains daily summaries nested under data, with a heartRate object.
            try:
                daily = self.get("/usersummary-service/v2/dailysummaries", {"startDate": a, "endDate": b}) or {}
                for item in daily.get("data", []):
                    day = item.get("calendarDate") or item.get("date")
                    hr = item.get("heartRate") or {}
                    val = number(hr.get("restingHeartRate") or item.get("restingHeartRate"))
                    if day and val and val > 0:
                        yield "resting_hr", day[:10], val
            except (SourceError, AttributeError, TypeError):
                pass
            cursor = last + timedelta(days=1)
