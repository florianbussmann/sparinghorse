"""Offline tests for the Garmin adapter: no Garmin credentials required."""
import io
import json
import os
import unittest
import zipfile
from unittest.mock import patch

from sh_sources import GarminSource, SourceError, normalized_activity, trimp, unpack_fit, TOKEN


class GarminTests(unittest.TestCase):
    def setUp(self):
        self.row = {"activityId": 1234, "activityName": "Morning run",
                    "activityType": {"typeKey": "trail_running", "typeId": 6},
                    "startTimeLocal": "2026-12-10 08:15:00", "distance": 10000,
                    "duration": 3600, "movingDuration": 3500, "elapsedDuration": 3700,
                    "averageHR": 150, "maxHR": 175, "averageRunningCadenceInStepsPerMinute": 170,
                    "elevationGain": 120, "avgGradeAdjustedSpeed": 3,
                    "aerobicTrainingEffect": 3.1}

    def test_normalization(self):
        a = normalized_activity(self.row, 50, 190, (.64, 1.92))
        self.assertEqual(a["id"], 1234)
        self.assertEqual(a["distance"], 10)
        self.assertEqual(a["date_time"], "2026-12-10T08:15:00")
        self.assertEqual(a["duration"], 3500)
        self.assertEqual(a["sport"]["name"], "trail running")
        self.assertAlmostEqual(a["gap"], 10.8)
        self.assertEqual(a["elevation_up"], 120)
        self.assertGreater(a["trimp"], 0)

    def test_missing_hr_not_faked(self):
        del self.row["averageHR"]
        self.assertIsNone(normalized_activity(self.row, 50, 190, (.64, 1.92))["trimp"])
        self.assertIsNone(trimp(3600, 195, 50, 190, (.64, 1.92)))
        self.assertIsNone(trimp(3600, 150, 195, 190, (.64, 1.92)))

    def test_auth_paging_and_vo2(self):
        calls = []
        def request(path, headers, **options):
            calls.append((path, headers, options))
            if path == TOKEN:
                return "example.token.signature"
            if "activitylist" in path:
                return json.dumps([self.row])
            if "maxmet" in path:
                return json.dumps([{"generic":{"calendarDate":"2026-12-10","vo2MaxPreciseValue":51.2},
                                     "cycling":{"vo2MaxValue":72}}])
            raise AssertionError(path)
        with patch.dict(os.environ, {"SH_GARMIN_REST_HR":"50","SH_GARMIN_MAX_HR":"190",
                                     "SH_GARMIN_TRIMP_MODEL":"male"}):
            client = GarminSource("fake-only", request=request)
            self.assertEqual(client.activities_page(2)[0]["id"], 1234)
            self.assertEqual(client.vo2_history("2026-12-01","2026-12-24"), {"2026-12-10":51.2})
        self.assertEqual(calls[0][1]["Authorization"], "ApiKey fake-only")
        self.assertEqual(calls[1][1]["Authorization"], "Bearer example.token.signature")
        self.assertEqual(calls[1][2]["params"]["start"], 100)
        self.assertEqual(sum(p == TOKEN for p, _, _ in calls), 1)

    def test_auth_refresh(self):
        tokens = iter(["first", "second"])
        def request(path, headers, **kwargs):
            if path == TOKEN:
                return next(tokens)
            if headers["Authorization"] == "Bearer first":
                raise SourceError("Garmin HTTP 401 on test")
            return "[]"
        self.assertEqual(GarminSource("fake",request=request).get("/test"), [])

    def test_fit_zip(self):
        raw = b"12345678.FITtest"
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("123.fit", raw)
        self.assertEqual(unpack_fit(out.getvalue()), raw)
        self.assertEqual(unpack_fit(raw), raw)
        with self.assertRaises(SourceError):
            unpack_fit(b"not a fit file")

    def test_missing_coefficients_rejected(self):
        with patch.dict(os.environ, {"SH_GARMIN_REST_HR":"50","SH_GARMIN_MAX_HR":"190",
                                     "SH_GARMIN_TRIMP_MODEL":""}):
            with self.assertRaises(SourceError):
                GarminSource("fake").hr_parameters()


if __name__ == "__main__":
    unittest.main()
