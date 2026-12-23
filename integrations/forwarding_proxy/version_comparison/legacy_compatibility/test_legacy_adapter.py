import json
import unittest

try:
    from .legacy_adapter import analyze_export, project_for_glanceslice, project_stream, transform
except ImportError:
    from legacy_adapter import analyze_export, project_for_glanceslice, project_stream, transform


class LegacyCompatibilityTests(unittest.TestCase):
    def test_keeps_native_provenance_and_payload_fields(self):
        native = {"entity": "editor.py", "time": 1000, "lineno": 8,
                  "cursorpos": 3, "human_line_changes": 2,
                  "user_agent": "vscode-hackatime/30.2.2008"}
        derived = transform(native, "workspace-sync/1.0")
        self.assertEqual(derived["derived_user_agent"], "workspace-sync/1.0")
        self.assertEqual(derived["source"]["heartbeat"], native)
        self.assertEqual(derived["source"]["user_agent"], native["user_agent"])
        self.assertEqual(derived["source"]["heartbeat"]["cursorpos"], 3)

    def test_rejects_unprovenanceable_payload(self):
        with self.assertRaises(ValueError):
            transform({"entity": "editor.py"}, "workspace-sync/1.0")

    def test_analyzes_real_shaped_export_without_deriving_rows(self):
        export = {"heartbeats": [
            {"id": 1, "time": 1000, "created_at": "1970-01-01T00:16:41+00:00",
             "user_agent": "vscode-hackatime/1", "entity": "a.py", "category": "coding",
             "editor": "vscode", "is_write": False, "human_line_changes": 2,
             "lineno": 4, "cursorpos": 1, "project": "glanceslice"},
            {"id": 2, "time": 1060, "created_at": "1970-01-01T00:17:33+00:00",
             "user_agent": "workspace-sync/1", "entity": "a.py", "category": "coding",
             "editor": "workspace-sync", "is_write": True, "human_line_changes": 0,
             "lines": 10, "project": "glanceslice"},
        ]}
        report = analyze_export(export)
        self.assertEqual(report["records"], 2)
        custom = report["labels"]["workspace-sync/1"]
        self.assertEqual(custom["cursor_pairs_present"], 0)
        self.assertEqual(custom["explicit_write_events"], 1)
        self.assertEqual(report["explanatory_findings"]["origin"]["status"], "unresolved")

    def test_projection_explains_each_compatibility_difference(self):
        native = {"entity": "C:/repo/glanceslice/editor.py", "time": 1000,
                  "lineno": 8, "cursorpos": 3, "human_line_changes": 2,
                  "is_write": False, "user_agent": "vscode-hackatime/30.2.2008"}
        result = project_for_glanceslice(native, root="C:/repo", project="glanceslice",
                                         category="coding", interval_seconds=60)
        projected = result["derived_view"]
        self.assertEqual(projected["entity"], "glanceslice/editor.py")
        self.assertEqual(projected["project"], "glanceslice")
        self.assertEqual(projected["category"], "coding")
        self.assertTrue(projected["is_write"])
        self.assertEqual(projected["human_line_changes"], 0)
        self.assertNotIn("lineno", projected)
        self.assertEqual(result["policy"]["interval_seconds"], 60)
        self.assertEqual(result["source"]["source"]["heartbeat"], native)

    def test_stream_uses_real_timestamps_and_does_not_create_events(self):
        events = [{"entity": "a.py", "time": 1000, "user_agent": "native"},
                  {"entity": "a.py", "time": 1030, "user_agent": "native"},
                  {"entity": "a.py", "time": 1060, "user_agent": "native"}]
        result = project_stream(events, interval_seconds=60)
        self.assertEqual(result["policy"]["admitted_events"], 2)
        self.assertEqual(result["policy"]["skipped_events"], 1)
        self.assertEqual([item["source"]["source"]["heartbeat"]["time"] for item in result["admitted"]], [1000, 1060])
        self.assertEqual(result["skipped"][0]["source"]["time"], 1030)
        self.assertEqual(result["admitted"][0]["field_changes"]["is_write"]["source"], None)


if __name__ == "__main__":
    unittest.main()
