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


def notebook_code_cells():
    notebook = json.loads((RESULTS_DIR / "footprint.ipynb").read_text())
    return ["".join(cell["source"]) for cell in notebook["cells"] if cell["cell_type"] == "code"]


def notebook_setup():
    namespace = {}
    exec(notebook_code_cells()[0], namespace)
    return namespace


def run_notebook():
    saved = {}
    original_savefig = Figure.savefig

    def record_savefig(figure, path, *args, **kwargs):
        saved[str(path)] = figure

    namespace = {}
    previous_dir = Path.cwd()
    copy_dir = Path(tempfile.mkdtemp()) / "results"
    shutil.copytree(RESULTS_DIR, copy_dir, ignore=shutil.ignore_patterns(".*", "*.png", "*.pdf"))
    Figure.savefig = record_savefig
    os.chdir(copy_dir)
    try:
        for source in notebook_code_cells():
            exec(source, namespace)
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


@unittest.skipUnless(
    all(database.is_file() for database in notebook_setup()["SOAK_DATABASES"]),
    "the soak databases are not on this machine",
)
class FootprintFigures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved, cls.namespace = run_notebook()
        cls.events = pd.read_csv(RESULTS_DIR / "soak-20261214" / "events.csv")

    @classmethod
    def tearDownClass(cls):
        plt.close("all")

    def test_saves_three_charts(self):
        charts = {path for path in self.saved if path.endswith(".png")}
        self.assertEqual(
            charts,
            {"comparison/footprint.png", "comparison/over-time.png", "soak-20261214/events.png"},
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

    def test_unexplained_disturbances_are_labelled(self):
        for moment in ["2026-12-08T09:56:00Z", "2026-12-11T13:54:00Z"]:
            with self.subTest(moment=moment):
                moment_s = pd.Timestamp(moment).timestamp()
                covering = self.events[(self.events["start_s"] <= moment_s) & (self.events["end_s"] >= moment_s)]
                unknown = covering[covering["kind"] == "Unknown"]
                self.assertEqual(set(" ".join(unknown["nodes"]).split()), {"edge-1", "edge-2", "edge-3"})
        self.assertIn("Unknown", texts_in(self.saved["comparison/over-time.png"]))

    def test_overlapping_events_merge_before_recovery_is_timed(self):
        merge_overlapping_events = self.namespace["merge_overlapping_events"]
        events = pd.DataFrame({
            "start_s": [0, 10, 30, 100],
            "end_s": [20, 25, 40, 110],
            "nodes": ["edge-1 edge-2", "edge-1", "edge-1", "edge-2"],
        })
        merged = merge_overlapping_events(events)
        self.assertEqual(
            list(merged.itertuples(index=False, name=None)),
            [("edge-1", 0, 25), ("edge-1", 30, 40), ("edge-2", 0, 20), ("edge-2", 100, 110)],
        )

    def test_no_recovery_is_timed_from_inside_another_event(self):
        disturbances = self.namespace["merge_overlapping_events"](self.events)
        for host, host_events in disturbances.groupby("host"):
            with self.subTest(host=host):
                self.assertTrue((host_events["start_s"].iloc[1:].to_numpy() > host_events["end_s"].iloc[:-1].to_numpy()).all())

    def test_baselines_are_metric_and_value(self):
        baselines = self.namespace["baselines"]
        self.assertEqual(baselines.columns.tolist(), ["metric", "value"])
        self.assertEqual(
            dict(zip(baselines["metric"], baselines["value"])),
            {
                "Idle CPU (% of one core)": 16.73,
                "Idle memory (MiB)": 372.52,
                "Spread of a 10 min idle baseline (percentage points)": 0.56,
                "Noise between two 60 s steady windows (percentage points)": 2.51,
                "Longest recovery after a disturbance (s)": 45,
                "Slowest request (ms)": 652.13,
                "Failed requests": 0,
                "EdgeCore, EdgeMesh agent and containerd memory (MiB)": 222.03,
                "EdgeCore CPU (% of one core)": 4.71,
                "EdgeMesh agent CPU (% of one core)": 0.92,
                "Sampler CPU (% of one core)": 0.73,
                "Sampler memory (MiB)": 1.06,
                "Wi-Fi signal on edge-1, edge-2, edge-3 (dBm)": "-20 / -31 / -22",
                "Wi-Fi link rate (Mbit/s)": 173.3,
                "Memory growth (MiB per day)": 6.09,
            },
        )

class JupyterFolders(unittest.TestCase):
    def test_jupyter_folders_are_ignored(self):
        for folder in [".ipynb_checkpoints", ".virtual_documents"]:
            with self.subTest(folder=folder):
                ignored = subprocess.run(["git", "check-ignore", "-q", f"{folder}/footprint.ipynb"], cwd=RESULTS_DIR)
                self.assertEqual(ignored.returncode, 0)

    def test_notebook_and_charts_stay_tracked(self):
        for path in ["footprint.ipynb", "comparison/over-time.png", "soak-20261214/events.csv"]:
            with self.subTest(path=path):
                tracked = subprocess.run(["git", "ls-files", "--error-unmatch", path], cwd=RESULTS_DIR, capture_output=True)
                self.assertEqual(tracked.returncode, 0)


class SupervisorNotebook(unittest.TestCase):
    def test_code_cells_open_collapsed(self):
        notebook = json.loads((RESULTS_DIR / "footprint.ipynb").read_text())
        shown = [
            cell["id"]
            for cell in notebook["cells"]
            if cell["cell_type"] == "code" and not cell["metadata"].get("jupyter", {}).get("source_hidden")
        ]
        self.assertEqual(shown, [], "code cells shown")

    def test_shows_only_charts_summary_and_baselines(self):
        notebook = json.loads((RESULTS_DIR / "footprint.ipynb").read_text())
        code_cells = [cell for cell in notebook["cells"] if cell["cell_type"] == "code"]
        tables = [cell["id"] for cell in code_cells if any(output["output_type"] == "execute_result" for output in cell["outputs"])]
        charts = [cell["id"] for cell in code_cells if any("image/png" in output.get("data", {}) for output in cell["outputs"])]
        self.assertEqual(tables, ["7926a012", "ae74a66c"])
        self.assertEqual(charts, ["3d74af11", "e348641b", "4338d172"])
        other = [
            output["output_type"]
            for cell in code_cells
            for output in cell["outputs"]
            if output["output_type"] in {"stream", "error"}
        ]
        self.assertEqual(other, [])


if __name__ == "__main__":
    unittest.main()
