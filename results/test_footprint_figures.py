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
            "Failed requests outside labelled events": [0.0, 0.0, 0.0],
        }
        for measure, values in expected.items():
            with self.subTest(measure=measure):
                self.assertEqual(baselines.loc[measure, routers].tolist(), values)

    def test_unexplained_disturbances_are_labelled(self):
        for moment in ["2026-12-08T09:56:00Z", "2026-12-11T13:54:00Z"]:
            with self.subTest(moment=moment):
                moment_s = pd.Timestamp(moment).timestamp()
                covering = self.events[(self.events["start_s"] <= moment_s) & (self.events["end_s"] >= moment_s)]
                unknown = covering[covering["kind"] == "Unknown"]
                self.assertEqual(set(" ".join(unknown["nodes"]).split()), {"edge-1", "edge-2", "edge-3"})
        self.assertIn("Unknown", texts_in(self.saved["comparison/over-time.png"]))

    def test_memory_growth_counts_anon_and_slab(self):
        growth = self.namespace["baselines"].set_index("measure").loc["Anonymous and slab memory growth"]
        for router, expected_mib_per_day in {"edge-1": 6.25, "edge-2": 6.06, "edge-3": 5.97}.items():
            with self.subTest(router=router):
                self.assertAlmostEqual(growth[router], expected_mib_per_day, delta=0.05)

    def test_baselines_cover_only_thesis_parameters(self):
        baselines = self.namespace["baselines"]
        self.assertEqual(
            baselines["thesis_parameter"].tolist(),
            [
                "Idle level",
                "Idle level",
                "Idle baseline, 10 min",
                "Steady window, 60 s",
                "Rest between runs, 60 s",
                "Request deadline, 2 s",
                "No failed requests in steady state",
                "Platform memory at idle, 70 MB to 1 GB",
                "Platform CPU at idle, EdgeMesh agent above EdgeCore",
                "Platform CPU at idle, EdgeMesh agent above EdgeCore",
                "Sampler overhead, 1 % CPU",
                "Sampler overhead, 20 MB",
                "Station differences",
                "Station differences",
                "To watch in long experiments",
            ],
        )
        by_measure = baselines.set_index("measure")
        expected = {
            "Whole router CPU, median": ("all", 16.73),
            "Spread of a 10 min window's median CPU, 95 % of windows": ("all", 0.56),
            "Difference between the median CPU of two adjacent 60 s windows, 95 % of pairs": ("all", 2.51),
            "Longest time until CPU is back in the normal band after a labelled event": ("all", 51.0),
            "Slowest request": ("all", 652.13),
            "Failed requests outside labelled events": ("all", 0.0),
            "EdgeCore, EdgeMesh agent and containerd resident set, median": ("all", 222.03),
            "EdgeCore CPU, median": ("all", 4.71),
            "EdgeMesh agent CPU, median": ("all", 0.92),
            "Process collection script CPU, median": ("all", 0.73),
            "Process collection script memory, median": ("all", 1.06),
            "Wi-Fi link rate, median": ("all", 173.3),
        }
        for measure, (column, value) in expected.items():
            with self.subTest(measure=measure):
                self.assertEqual(by_measure.loc[measure, column], value)
        self.assertIn("less CPU than EdgeCore", by_measure.loc["EdgeCore CPU, median", "proposal"])
        self.assertIn("long experiments", by_measure.loc["Anonymous and slab memory growth", "proposal"])
        cells = baselines.astype(str).to_numpy().ravel()
        self.assertEqual([cell for cell in cells if "H0" in cell or "H7" in cell], [])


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
        self.assertEqual(len(charts), 4)
        other = [output["output_type"] for cell in code_cells for output in cell["outputs"] if output["output_type"] == "stream"]
        self.assertEqual(other, [])

    def test_baselines_show_full_proposals(self):
        notebook = json.loads((RESULTS_DIR / "footprint.ipynb").read_text())
        baselines_cell = next(cell for cell in notebook["cells"] if cell.get("id") == "ae74a66c")
        html = "".join(baselines_cell["outputs"][0]["data"]["text/html"])
        self.assertIn("Check it against an image pull in the pilot.", html)


if __name__ == "__main__":
    unittest.main()
