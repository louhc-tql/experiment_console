"""Workspace selectors resolve the workspace title segment, not the active tab."""
import unittest

from notification_routing import matching_window


class WorkspaceMatchingTests(unittest.TestCase):
    def test_localized_workspace_suffix(self):
        windows = [
            (1, "bash - ilab (工作区) - Visual Studio Code"),
            (2, "ilab - intern (工作区) - Visual Studio Code"),
        ]
        self.assertEqual(matching_window(windows, "workspace:ilab"), 1)
        self.assertEqual(matching_window(windows, "workspace:intern"), 2)
        self.assertIsNone(matching_window(windows[1:], "workspace:ilab"))

    def test_workspace_marker_and_remote_suffix(self):
        for title in (
            "bash - ilab (工作区) [SSH: gpu-a] - Visual Studio Code",
            "bash - ilab [SSH: gpu-a] (Workspace) - Visual Studio Code",
            "bash - ilab [SSH: gpu-a] - Visual Studio Code",
        ):
            with self.subTest(title=title):
                self.assertEqual(matching_window([(1, title)], "workspace:ilab"), 1)

    def test_ambiguous_workspace_still_requires_unique_window(self):
        windows = [
            (1, "bash - ilab (工作区) - Visual Studio Code"),
            (2, "README - ilab [SSH: gpu-a] - Visual Studio Code"),
        ]
        self.assertIsNone(matching_window(windows, "workspace:ilab"))
