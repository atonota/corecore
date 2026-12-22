# SPDX-License-Identifier: MIT
"""G-156: a large file is cut into chunks that fit the model, without a site or a database."""

import importlib.util
import json
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
GATEWAY = ROOT / "apps" / "platform_core" / "platform_core" / "model_gateway"
INSTRUCTION = "Summarize the text."
OUTPUT_LIMIT = 500


def stand_in(name, **members):
    module = types.ModuleType(name)
    vars(module).update(members)
    return module


def load(filename, stand_ins):
    spec = importlib.util.spec_from_file_location("large_file_chunking_" + filename[:-3], GATEWAY / filename)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stand_ins):
        spec.loader.exec_module(module)
    return module


def load_large_file():
    """Import the real chunking code and the real request rules with stand-ins for the site."""
    frappe = stand_in("frappe", conf={})
    policy = load(
        "policy.py",
        {
            "frappe": frappe,
            "platform_core": stand_in("platform_core"),
            "platform_core.privacy": stand_in("platform_core.privacy"),
            "platform_core.privacy.masking": stand_in("platform_core.privacy.masking", mask_text=None),
        },
    )
    # The cost of a chunk comes from the price list. The stand-ins return the price a test wrote.
    ledger = stand_in("ledger", price=lambda model, prompt_size, limit: model.chunk_price)
    gateway = stand_in("gateway", input_token_bound=lambda model, request: model.context_size)
    return load(
        "large_file.py",
        {
            "frappe": frappe,
            "frappe.utils": stand_in("frappe.utils", add_to_date=None, now_datetime=None),
            "pypdf": stand_in("pypdf", PdfReader=None),
            "platform_core": stand_in("platform_core"),
            "platform_core.model_gateway": stand_in(
                "platform_core.model_gateway", gateway=gateway, ledger=ledger, policy=policy
            ),
            "platform_core.model_gateway.policy": policy,
        },
    )


large_file = load_large_file()
Denied = large_file.Denied
# Bytes the instruction and the empty request frame take from every chunk.
OVERHEAD = len(json.dumps([large_file.messages(INSTRUCTION, ""), [], None]).encode())


def page(text):
    return SimpleNamespace(extract_text=lambda: text)


def target(context_size, chunk_price=Decimal("0.10"), currency="USD", active=True):
    model = SimpleNamespace(context_size=context_size, cost_currency=currency, chunk_price=chunk_price)
    return SimpleNamespace(active=active, model=model)


def target_with_room(room, **fields):
    """Return a target whose context leaves `room` bytes of text for one chunk."""
    return target(OUTPUT_LIMIT + OVERHEAD + room, **fields)


class PageTextTests(unittest.TestCase):
    def test_pages_are_read_in_order_and_a_page_without_text_goes_to_the_reader(self):
        scanned = page("  \n")
        seen = []

        def read_scanned_page(index, scanned_page):
            seen.append((index, scanned_page))
            return "text from the image"

        texts = large_file.page_texts([page("first"), scanned, page("third")], read_scanned_page)
        self.assertEqual(texts, ["first", "text from the image", "third"])
        self.assertEqual(seen, [(1, scanned)])

    def test_scanned_page_without_a_reader_stops_the_file(self):
        with self.assertRaises(Denied) as refused:
            large_file.page_texts([page("first"), page("")], None)
        self.assertEqual((refused.exception.status, refused.exception.code), (422, "ocr_unavailable"))

    def test_broken_characters_are_replaced_so_the_text_can_be_sent(self):
        (text,) = large_file.page_texts([page("broken \ud800 text")], None)
        self.assertEqual(text, "broken ? text")
        text.encode()


class SizeTests(unittest.TestCase):
    def test_size_is_the_byte_count_inside_the_request_body(self):
        # A quote and a line break take two bytes in JSON. A Turkish letter takes two bytes in UTF-8.
        for text, size in (("abc", 3), ('"', 2), ("\n", 2), ("ş", 2), ("", 0)):
            with self.subTest(text=text):
                self.assertEqual(large_file._size(text), size)


class BudgetTests(unittest.TestCase):
    def test_smallest_context_of_the_active_targets_sets_the_room_for_text(self):
        targets = [target_with_room(900), target_with_room(40), target_with_room(8, active=False)]
        active, budget = large_file._budget(INSTRUCTION, targets, OUTPUT_LIMIT)
        self.assertEqual(active, targets[:2])
        self.assertEqual(budget, 40)

    def test_route_without_an_active_target_is_refused(self):
        with self.assertRaises(Denied) as refused:
            large_file._budget(INSTRUCTION, [target_with_room(900, active=False)], OUTPUT_LIMIT)
        self.assertEqual((refused.exception.status, refused.exception.code), (503, "provider_unavailable"))

    def test_context_without_room_for_text_is_refused(self):
        with self.assertRaises(Denied) as refused:
            large_file._budget(INSTRUCTION, [target_with_room(large_file.MIN_CHUNK_BYTES - 1)], OUTPUT_LIMIT)
        self.assertEqual((refused.exception.status, refused.exception.code), (400, "context_too_small"))


class ChunkTests(unittest.TestCase):
    def test_pages_fill_a_chunk_and_each_chunk_records_its_pages(self):
        chunks = large_file._chunks(["aaaa", "bbbb", "cccc"], 10)
        self.assertEqual(
            [(chunk.index, chunk.first_page, chunk.last_page, chunk.text) for chunk in chunks],
            [(0, 0, 1, "aaaa\nbbbb"), (1, 2, 2, "cccc")],
        )

    def test_no_chunk_is_larger_than_the_room_for_text(self):
        pages = [f"page {number} has some words" for number in range(30)] + ["x" * 95, "ş" * 40]
        for budget in (8, 23, 64, 200):
            with self.subTest(budget=budget):
                chunks = large_file._chunks(pages, budget)
                self.assertTrue(all(large_file._size(chunk.text) <= budget for chunk in chunks))
                self.assertEqual([chunk.index for chunk in chunks], list(range(len(chunks))))

    def test_page_larger_than_a_chunk_is_cut_at_a_space(self):
        # A cut at the byte limit would end the first part with the first "c".
        chunks = large_file._chunks(["aa", "aaa bb ccc ddd", "bb"], 8)
        self.assertEqual(
            [(chunk.first_page, chunk.last_page, chunk.text) for chunk in chunks],
            [(0, 0, "aa"), (1, 1, "aaa bb "), (1, 1, "ccc ddd"), (2, 2, "bb")],
        )

    def test_word_longer_than_a_chunk_is_cut_without_losing_text(self):
        self.assertEqual(large_file._split("abcdefghij", 4), ["abcd", "efgh", "ij"])


class PlanTests(unittest.TestCase):
    PAGES = ("aaaa", "bbbb")  # Two chunks when the room for text is eight bytes.

    def plan(self, *targets, max_chunks=None):
        return large_file.plan(list(self.PAGES), list(targets), INSTRUCTION, OUTPUT_LIMIT, max_chunks)

    def test_cost_is_the_dearest_target_for_every_chunk(self):
        planned = self.plan(target_with_room(8), target_with_room(8, chunk_price=Decimal("0.25")))
        self.assertEqual(planned.chunk_count, 2)
        self.assertEqual((planned.estimated_cost, planned.currency), (Decimal("0.50"), "USD"))

    def test_cost_is_unknown_when_one_price_is_unknown(self):
        planned = self.plan(target_with_room(8), target_with_room(8, chunk_price=None))
        self.assertEqual((planned.chunk_count, planned.estimated_cost, planned.currency), (2, None, None))

    def test_cost_is_unknown_when_the_targets_use_different_currencies(self):
        planned = self.plan(target_with_room(8), target_with_room(8, currency="EUR"))
        self.assertEqual((planned.estimated_cost, planned.currency), (None, None))

    def test_file_with_more_chunks_than_the_limit_is_refused(self):
        with self.assertRaises(Denied) as refused:
            self.plan(target_with_room(8), max_chunks=1)
        self.assertEqual((refused.exception.status, refused.exception.code), (413, "file_too_large"))


if __name__ == "__main__":
    unittest.main()
