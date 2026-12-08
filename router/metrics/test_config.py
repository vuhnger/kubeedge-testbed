import os
import subprocess
import tempfile
import unittest
from pathlib import Path

METRICS_DIR = Path(__file__).resolve().parent
CONFIG = METRICS_DIR / "telegraf.conf"
STATION_DUMP_COMMAND = '[["iw", "dev", "wlan0", "station", "dump"]]'


def sample_wifi(station_dump: Path) -> list[str]:
    config_text = CONFIG.read_text()
    assert STATION_DUMP_COMMAND in config_text
    with tempfile.TemporaryDirectory() as directory:
        config = Path(directory) / "telegraf.conf"
        config.write_text(config_text.replace(STATION_DUMP_COMMAND, f'[["cat", "{station_dump}"]]'))
        sample = subprocess.run(
            [os.environ["TELEGRAF"], "--config", str(config), "--test", "--input-filter", "exec"],
            capture_output=True,
            text=True,
            check=True,
        )
    return [line for line in sample.stdout.splitlines() if line.startswith("> wifi,")]


class TelegrafConfigTest(unittest.TestCase):
    def test_config_loads(self) -> None:
        subprocess.run([os.environ["TELEGRAF"], "config", "check", "--config", str(CONFIG)], check=True)

    def test_reads_the_link_counters_from_a_station_dump(self) -> None:
        (line,) = sample_wifi(METRICS_DIR / "testdata/station-dump.txt")

        fields = dict(field.split("=") for field in line.split(" ")[-2].split(","))
        self.assertEqual(
            fields,
            {
                "signal_dbm": "-14i",
                "rx_bitrate_mbit": "173.3",
                "tx_bytes": "1235711i",
                "rx_bytes": "1846215i",
                "tx_packets": "8532i",
                "rx_packets": "14021i",
                "tx_duration_us": "2231412i",
                "rx_duration_us": "1984211i",
                "beacon_loss": "0i",
                "rx_drop_misc": "37i",
                "connected_time_s": "1009i",
            },
        )

    def test_writes_no_wifi_sample_without_a_station(self) -> None:
        with tempfile.NamedTemporaryFile() as empty_station_dump:
            self.assertEqual(sample_wifi(Path(empty_station_dump.name)), [])


if __name__ == "__main__":
    unittest.main()
