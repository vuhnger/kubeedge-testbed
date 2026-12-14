import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RESULTS_DIR = Path(__file__).resolve().parent
os.environ.setdefault("MPLCONFIGDIR", tempfile.mkdtemp())

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.figure import Figure

TIME_CHARTS = ["comparison/over-time.png", "soak-20261214/events.png"]


def run_notebook():
    saved = {}
    original_savefig = Figure.savefig

    def record_savefig(figure, path, *args, **kwargs):
        saved[str(path)] = figure

    notebook = json.loads((RESULTS_DIR / "footprint.ipynb").read_text())
    namespace = {}
    previous_dir = Path.cwd()
    copy_dir = Path(tempfile.mkdtemp()) / "results"
    shutil.copytree(RESULTS_DIR, copy_dir, ignore=shutil.ignore_patterns(".*", "*.png", "*.pdf"))
    Figure.savefig = record_savefig
    os.chdir(copy_dir)
    try:
        for cell in notebook["cells"]:
            if cell["cell_type"] == "code":
                exec("".join(cell["source"]), namespace)
    finally:
        Figure.savefig = original_savefig
        os.chdir(previous_dir)
    return saved, namespace


def tick_label_texts(axes):
    axes.figure.canvas.draw()
    return [label.get_text() for label in axes.get_xticklabels() if label.get_visible() and label.get_text()]


def overlapping_tick_labels(axes):
    axes.figure.canvas.draw()
    renderer = axes.figure.canvas.get_renderer()
    labels = [label for label in axes.get_xticklabels() if label.get_visible() and label.get_text()]
    boxes = [label.get_window_extent(renderer) for label in labels]
    return [
        (labels[index].get_text(), labels[index + 1].get_text())
        for index in range(len(boxes) - 1)
        if boxes[index].x1 > boxes[index + 1].x0
    ]


def texts_in(figure):
    texts = [text.get_text() for axes in figure.axes for text in axes.texts]
    texts += [label.get_text() for axes in figure.axes for label in axes.get_yticklabels() if label.get_visible()]
    return texts


class FootprintFigures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved, cls.namespace = run_notebook()
        cls.events = pd.read_csv(RESULTS_DIR / "soak-20261214" / "events.csv")

    @classmethod
    def tearDownClass(cls):
        plt.close("all")

    def test_saves_four_charts(self):
        charts = {path for path in self.saved if path.endswith(".png")}
        self.assertEqual(
            charts,
            {"comparison/footprint.png", "comparison/over-time.png", "soak-20261214/events.png", "baselines/window-length.png"},
        )

    def test_every_panel_shows_its_time_axis(self):
        for chart in TIME_CHARTS:
            self.assertIn(chart, self.saved)
            for axes in self.saved[chart].axes:
                with self.subTest(chart=chart, panel=axes.get_title(loc="left")):
                    self.assertGreaterEqual(len(tick_label_texts(axes)), 2)

    def test_time_labels_do_not_overlap(self):
        for chart in TIME_CHARTS:
            for axes in self.saved[chart].axes:
                with self.subTest(chart=chart, panel=axes.get_title(loc="left")):
                    self.assertEqual(overlapping_tick_labels(axes), [])

    def test_charts_name_every_event_kind(self):
        self.assertIn("Image pulled into RAM", set(self.events.get("kind", [])))
        over_time = texts_in(self.saved["comparison/over-time.png"])
        for kind in self.events["kind"].unique():
            self.assertIn(kind, over_time)
        on_event_day = self.events["start_utc"].str.startswith("2026-12-13")
        events_chart = texts_in(self.saved["soak-20261214/events.png"])
        for kind in self.events.loc[on_event_day, "kind"].unique():
            self.assertIn(kind, events_chart)
        self.assertNotIn("Image pulled into RAM", events_chart)

    def test_baselines_stay_unchanged(self):
        baselines = self.namespace["baselines"].set_index("measure")
        routers = ["edge-1", "edge-2", "edge-3"]
        expected = {
            "Wi-Fi signal since the access point was handled on 13 December, median": [-20.0, -31.0, -22.0],
            "Request answered on the same router, median": [3.19, 3.23, 3.20],
            "Request answered on another router, median": [15.66, 15.72, 15.69],
            "Failed requests outside labelled events": [0.0, 0.0, 0.0],
        }
        for measure, values in expected.items():
            with self.subTest(measure=measure):
                self.assertEqual(baselines.loc[measure, routers].tolist(), values)


class JupyterFolders(unittest.TestCase):
    def test_jupyter_folders_are_ignored(self):
        for folder in [".ipynb_checkpoints", ".virtual_documents"]:
            with self.subTest(folder=folder):
                ignored = subprocess.run(["git", "check-ignore", "-q", f"{folder}/footprint.ipynb"], cwd=RESULTS_DIR)
                self.assertEqual(ignored.returncode, 0)

    def test_notebook_and_charts_stay_tracked(self):
        for path in ["footprint.ipynb", "comparison/over-time.png", "soak-20261214/events.csv"]:
            with self.subTest(path=path):
                ignored = subprocess.run(["git", "check-ignore", "-q", path], cwd=RESULTS_DIR)
                self.assertEqual(ignored.returncode, 1)


if __name__ == "__main__":
    unittest.main()
