"""Portable PNG output, private-card safety, reusable layouts, and offline export."""

import io
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

from blackjack_trainer.cli import main
from blackjack_trainer.presentation.card_png import (
    CardRow,
    CardTable,
    render_card_table,
)

PILLOW_AVAILABLE = find_spec("PIL") is not None
if PILLOW_AVAILABLE:
    from PIL import Image


def table() -> CardTable:
    return CardTable(
        "Practice - Question 1",
        CardRow("Dealer", (10,)),
        (CardRow("Your hand", (11, 6), total="7/17", active=True),),
        "Choose an action below.",
    )


class CardDataTests(unittest.TestCase):
    def test_invalid_ranks_and_unbounded_rows_are_rejected(self) -> None:
        for value in (True, 1, 12, "A", 2.0):
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                CardRow("Hand", (value,))
        for cards in ([8, 8], (2,) * 23):
            with self.subTest(cards=cards), self.assertRaises((TypeError, ValueError)):
                CardRow("Hand", cards)
        for players in ((), [CardRow("Hand", (8,))], (CardRow("Hand", (8,)),) * 13):
            with (
                self.subTest(players=players),
                self.assertRaises((TypeError, ValueError)),
            ):
                CardTable("Cards", CardRow("Dealer", (10,)), players)

    def test_bad_labels_and_types_are_rejected_before_rendering(self) -> None:
        for label in ("", " ", "line\nbreak", "a" * 121, None):
            with self.subTest(label=label), self.assertRaises((TypeError, ValueError)):
                CardRow(label, (8,))
        with self.assertRaises((TypeError, ValueError)):
            CardRow("Hand", (8,), active=1)
        with self.assertRaises((TypeError, ValueError)):
            CardTable("Cards", None, (CardRow("Hand", (8,)),))
        with self.assertRaises(TypeError):
            render_card_table(None)

    def test_data_and_text_cli_import_without_pillow(self) -> None:
        script = """
import importlib.abc
import sys
class BlockPillow(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "PIL" or fullname.startswith("PIL."):
            raise ModuleNotFoundError("Pillow deliberately blocked")
sys.meta_path.insert(0, BlockPillow())
from blackjack_trainer.presentation.card_png import CardRow, CardTable
from blackjack_trainer.telegram.service import FoundationService
from blackjack_trainer.cli import main
CardTable("Cards", CardRow("Dealer", (10,)), (CardRow("Hand", (11, 6)),))
assert "PIL" not in sys.modules
assert main(["--help"]) == 0
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", script],
            capture_output=True,
            text=True,
            env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src")),
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("render-cards", result.stdout)


@unittest.skipUnless(PILLOW_AVAILABLE, "Install optional rendering dependencies")
class CardPngTests(unittest.TestCase):
    def open_png(self, content: bytes):
        self.assertTrue(content.startswith(b"\x89PNG\r\n\x1a\n"))
        image = Image.open(io.BytesIO(content))
        image.load()
        self.addCleanup(image.close)
        self.assertEqual(image.format, "PNG")
        self.assertEqual(image.mode, "RGB")
        self.assertLessEqual(sum(image.size), 10000, "PNG exceeds Telegram photo dimensions")
        self.assertLess(len(content), 10 * 1024 * 1024, "PNG exceeds Telegram photo upload size")
        return image

    def test_png_is_opaque_and_all_values_have_distinct_artwork(self) -> None:
        outputs = []
        for value in range(2, 12):
            rendered = render_card_table(replace(table(), players=(CardRow("Hand", (value,)),)))
            self.open_png(rendered)
            outputs.append(rendered)
        self.assertEqual(len(set(outputs)), 10)

    def test_hidden_back_and_repeated_values_are_preserved(self) -> None:
        hidden = replace(table(), dealer=CardRow("Dealer", (10, None)))
        visible = replace(hidden, dealer=CardRow("Dealer", (10, 10)))
        self.assertNotEqual(render_card_table(hidden), render_card_table(visible))
        single = replace(table(), players=(CardRow("Hand", (8,)),))
        repeated = replace(single, players=(CardRow("Hand", (8, 8)),))
        self.assertNotEqual(render_card_table(single), render_card_table(repeated))
        self.open_png(render_card_table(repeated))

    def test_one_visible_dealer_card_and_hidden_cards_never_show_a_total(self) -> None:
        for cards in ((10,), (11, None), (None,), ()):
            with self.subTest(cards=cards):
                without_total = replace(table(), dealer=CardRow("Dealer", cards))
                with_total = replace(without_total, dealer=CardRow("Dealer", cards, total="21"))
                self.assertEqual(render_card_table(without_total), render_card_table(with_total))
        known = replace(table(), dealer=CardRow("Dealer", (10, 6)))
        self.assertNotEqual(
            render_card_table(known),
            render_card_table(replace(known, dealer=CardRow("Dealer", (10, 6), total="16"))),
        )

    def test_twelve_long_hands_and_labels_remain_a_bounded_valid_photo(self) -> None:
        dense = CardTable(
            "Long title " * 20,
            CardRow("Dealer", (10, None), total="16"),
            tuple(
                CardRow(
                    ("Original base hand " + str(index)) * 5,
                    (11,) * 22,
                    total="22",
                    active=index == 0,
                )
                for index in range(12)
            ),
            "Rendering preview " * 12,
        )
        dense_image = self.open_png(render_card_table(dense))
        ordinary = self.open_png(render_card_table(table()))
        self.assertGreater(dense_image.height, ordinary.height)

    def test_concurrent_rendering_does_not_contaminate_other_boards(self) -> None:
        first = table()
        second = replace(first, players=(CardRow("Other hand", (8, 8), total="16"),))
        expected_first, expected_second = (
            render_card_table(first),
            render_card_table(second),
        )
        inputs = [first, second, first, second, first, second]
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(render_card_table, inputs))
        self.assertEqual(results, [expected_first, expected_second] * 3)
        self.assertEqual(render_card_table(first), expected_first)
        self.assertNotEqual(expected_first, expected_second)


class CardPreviewCommandTests(unittest.TestCase):
    @unittest.skipUnless(PILLOW_AVAILABLE, "Install optional rendering dependencies")
    def test_cli_exports_multiple_hands_without_bot_or_database(self) -> None:
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "preview.png"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "render-cards",
                            "--player",
                            "A,6",
                            "--player",
                            "8,8",
                            "--dealer",
                            "10,?",
                            "--output",
                            str(output),
                        ]
                    ),
                    0,
                )
            with Image.open(output) as image:
                self.assertEqual(image.format, "PNG")
            self.assertEqual(list(Path(temporary).iterdir()), [output])

    def test_invalid_cards_and_non_png_destination_have_clean_argument_errors(
        self,
    ) -> None:
        for arguments in (
            ["--player", "1,8", "--dealer", "10"],
            ["--player", "8,8", "--dealer", "22"],
        ):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main(["render-cards", *arguments, "--output", "unused.png"])
            self.assertEqual(error.exception.code, 2)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(
                [
                    "render-cards",
                    "--player",
                    "8,8",
                    "--dealer",
                    "10",
                    "--output",
                    "unused.jpg",
                ]
            )
        self.assertEqual(error.exception.code, 2)

    def test_missing_pillow_is_a_helpful_error_without_writing_output(self) -> None:
        script = """
import importlib.abc
import sys
class BlockPillow(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "PIL" or fullname.startswith("PIL."):
            raise ModuleNotFoundError("Pillow deliberately blocked")
sys.meta_path.insert(0, BlockPillow())
from blackjack_trainer.cli import main
main(["render-cards", "--player", "8,8", "--dealer", "10", "--output", sys.argv[1]])
"""
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "missing.png"
            result = subprocess.run(
                [sys.executable, "-B", "-c", script, str(output)],
                capture_output=True,
                text=True,
                env=dict(
                    os.environ,
                    PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
                ),
                timeout=20,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("rendering", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
