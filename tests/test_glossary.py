import os
import tempfile

# Redirect the XDG directories before deepl_linux computes its paths.
_TMP = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP.name, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TMP.name, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_TMP.name, "cache")
os.environ["DEEPL_API_HOST"] = "http://127.0.0.1:9"  # never the real API

import dataclasses  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

from deepl_linux import glossary  # noqa: E402
from deepl_linux.api import DeepLError  # noqa: E402
from deepl_linux.config import DATA_DIR  # noqa: E402
from deepl_linux.glossary import Glossary, GlossaryError, Term  # noqa: E402

CAT = Term("EN", "TR", "cat", "kedi")
DOG = Term("EN", "TR", "dog", "köpek")
HAUS = Term("DE", "TR", "Haus", "ev")


class FakeClient:
    """Records the glossary calls; `fail` maps a method name to the errors it raises first."""

    def __init__(self, key="one:fx"):
        self.auth_key = key
        self.calls = []
        self.fail = {}
        self.created = 0
        self.during = None

    def _call(self, name, *args):
        self.calls.append((name, *args))
        if self.during:
            self.during()
        if self.fail.get(name):
            raise self.fail[name].pop(0)

    def create_glossary(self, name, dictionaries):
        self._call("create", name, dictionaries)
        self.created += 1
        return f"g{self.created}"

    def replace_dictionary(self, glossary_id, dictionary):
        self._call("replace", glossary_id, dictionary)

    def delete_dictionary(self, glossary_id, source_lang, target_lang):
        self._call("delete_dictionary", glossary_id, source_lang, target_lang)

    def delete_glossary(self, glossary_id):
        self._call("delete", glossary_id)

    def take(self):
        calls, self.calls = self.calls, []
        return calls


def dictionary(source, target, entries):
    return {"source_lang": source, "target_lang": target, "entries": entries, "entries_format": "tsv"}


class GlossaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "glossary.json"
        self.client = FakeClient()

    def make(self, *terms):
        g = Glossary(self.path)
        for term in terms:
            g.add(term)
        return g

    def synced(self, *terms):
        g = self.make(*terms)
        g.sync(self.client)
        self.client.take()
        return g


class LocalTest(GlossaryTest):
    def test_default_path(self):
        self.assertEqual(Glossary().path, DATA_DIR / "glossary.json")

    def test_starts_empty(self):
        g = self.make()
        self.assertEqual((g.terms, g.pending, g.request_id, g.revision), ([], False, "", 0))
        self.assertFalse(self.path.exists())

    def test_add_and_remove_are_written_at_once(self):
        g = self.make(CAT, DOG)
        self.assertEqual(Glossary(self.path).terms, [CAT, DOG])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        g.remove(CAT)
        g.remove(HAUS)  # not there: nothing happens
        self.assertEqual(Glossary(self.path).terms, [DOG])
        self.assertEqual(os.listdir(self.path.parent), ["glossary.json"])

    def test_same_pair_and_source_is_replaced(self):
        new = Term("EN", "TR", "cat", "pisi")
        other = Term("EN", "DE", "cat", "Katze")
        g = self.make(CAT, DOG, other, new)
        self.assertEqual(g.terms, [new, DOG, other])

    def test_terms_are_normalised(self):
        g = self.make(Term("en", "en-US".replace("en", "de"), "  cat \n", "\tKatze "))
        self.assertEqual(g.terms, [Term("EN", "DE", "cat", "Katze")])

    def test_invalid_terms(self):
        g = self.make()
        bad = [("EN", "TR", "", "x"), ("EN", "TR", "x", "   "), ("EN", "TR", "a\tb", "x"),
               ("EN", "TR", "x", "a\nb"), ("EN", "TR", "a\rb", "x"), ("EN", "TR", "a\x00b", "x"),
               ("EN", "TR", "a\u2028b", "x"), ("EN", "TR", "\ud800", "x"), ("EN", "TR", "ş" * 513, "x"),
               ("EN", "EN", "x", "y"), ("EN-GB", "EN-US", "x", "y"), ("", "TR", "x", "y"),
               ("EN", "", "x", "y"), ("E1", "TR", "x", "y")]
        for values in bad:
            with self.subTest(values=values), self.assertRaises(GlossaryError):
                g.add(Term(*values))
        self.assertEqual(g.terms, [])
        g.add(Term("EN", "TR", "ş" * 512, "x"))  # exactly 1024 bytes

    def test_term_is_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            CAT.source = "x"

    def test_returned_list_is_a_copy(self):
        g = self.make(CAT)
        g.terms.clear()
        self.assertEqual(g.terms, [CAT])

    def test_write_failure(self):
        g = self.make(CAT)
        with mock.patch.object(glossary.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(GlossaryError):
                g.add(DOG)
            with self.assertRaises(GlossaryError):
                g.remove(CAT)
        self.assertEqual(g.terms, [CAT])
        self.assertEqual(os.listdir(self.path.parent), ["glossary.json"])

    def test_damaged_file_is_kept_as_bak(self):
        backup = self.path.with_name("glossary.json.bak")
        for data in (b"{", b"\xff\xfe", b"[]", b'{"terms": 5}', b"[" * 100000,
                     b'{"terms": [], "accounts": 3}'):
            with self.subTest(data=data[:20]):
                self.path.write_bytes(data)
                backup.unlink(missing_ok=True)
                self.assertEqual(Glossary(self.path).terms, [])
                self.assertEqual(backup.read_bytes(), data)
                self.assertEqual(backup.stat().st_mode & 0o777, 0o600)

    def test_usable_terms_of_a_damaged_file_survive(self):
        data = json.dumps({"terms": [dataclasses.asdict(CAT), {"source": "x"}, 7]}).encode()
        self.path.write_bytes(data)
        self.assertEqual(Glossary(self.path).terms, [CAT])
        self.assertEqual(self.path.with_name("glossary.json.bak").read_bytes(), data)
        self.assertEqual(Glossary(self.path).terms, [CAT])


class SyncTest(GlossaryTest):
    def test_creates_one_glossary(self):
        g = self.make(DOG, HAUS, CAT)
        self.assertEqual((g.pending, g.request_id), (True, ""))
        g.sync(self.client)
        self.assertEqual(self.client.take(), [("create", "deepl-linux", [
            dictionary("en", "tr", "cat\tkedi\ndog\tköpek"), dictionary("de", "tr", "Haus\tev")])])
        self.assertEqual((g.pending, g.request_id, g.revision), (False, "g1", 1))

        again = Glossary(self.path)
        self.assertEqual((again.pending, again.request_id), (False, "g1"))
        again.sync(self.client)
        self.assertEqual(self.client.take(), [])
        self.assertEqual(again.revision, 0)  # nothing changed

    def test_key_is_not_stored(self):
        self.client = FakeClient("very-secret:fx")
        self.synced(CAT)
        text = self.path.read_text()
        self.assertNotIn("very-secret", text)
        self.assertIn(hashlib.sha256(b"very-secret:fx").hexdigest()[:16], text)

    def test_only_changed_pairs_are_sent(self):
        g = self.synced(CAT, HAUS)
        g.add(DOG)
        self.assertTrue(g.pending)
        g.sync(self.client)
        self.assertEqual(self.client.take(),
                         [("replace", "g1", dictionary("en", "tr", "cat\tkedi\ndog\tköpek"))])
        self.assertFalse(g.pending)

    def test_emptied_pair_is_deleted_after_the_new_ones_are_sent(self):
        g = self.synced(CAT)
        g.remove(CAT)
        g.add(HAUS)
        g.sync(self.client)
        self.assertEqual(self.client.take(), [("replace", "g1", dictionary("de", "tr", "Haus\tev")),
                                              ("delete_dictionary", "g1", "en", "tr")])
        self.assertFalse(g.pending)

    def test_no_terms_left(self):
        g = self.synced(CAT)
        g.remove(CAT)
        self.assertEqual((g.pending, g.request_id), (True, ""))
        g.sync(self.client)
        self.assertEqual(self.client.take(), [("delete", "g1")])
        self.assertFalse(g.pending)
        g.sync(self.client)
        self.assertEqual(self.client.take(), [])

    def test_already_deleted_glossary(self):
        g = self.synced(CAT)
        g.remove(CAT)
        self.client.fail["delete"] = [DeepLError("gone", 404)]
        g.sync(self.client)
        self.assertFalse(g.pending)

    def test_missing_glossary_is_created_again(self):
        for method, change in (("replace", lambda g: g.add(DOG)),
                               ("delete_dictionary", lambda g: g.remove(HAUS))):
            with self.subTest(method=method):
                self.path.unlink(missing_ok=True)
                self.client = FakeClient()
                g = self.synced(CAT, HAUS)
                change(g)
                self.client.fail[method] = [DeepLError("gone", 404)]
                self.client.fail["delete"] = [DeepLError("gone", 404)]
                g.sync(self.client)
                self.assertEqual([c[0] for c in self.client.take()], [method, "delete", "create"])
                self.assertEqual((g.pending, g.request_id), (False, "g2"))

    def test_failure_is_passed_on_and_stays_pending(self):
        g = self.make(CAT)
        self.client.fail["create"] = [DeepLError("kota", 456)]
        with self.assertRaises(DeepLError):
            g.sync(self.client)
        self.assertEqual((g.pending, g.request_id, g.revision), (True, "", 0))

    def test_partial_progress_is_remembered(self):
        g = self.synced(CAT, HAUS)
        g.add(DOG)
        g.add(Term("DE", "TR", "Hund", "köpek"))
        sent = []

        def fail_second(glossary_id, content):
            if sent:
                raise DeepLError("x", 500)
            sent.append(content["source_lang"])

        self.client.replace_dictionary = fail_second
        with self.assertRaises(DeepLError):
            g.sync(self.client)
        del self.client.replace_dictionary
        g.sync(self.client)
        self.assertEqual([c[2]["source_lang"] for c in self.client.take()],
                         [code for code in ("en", "de") if code not in sent])

    def test_change_made_during_sync_stays_pending(self):
        g = self.make(CAT)
        self.client.during = lambda: g.add(DOG)
        g.sync(self.client)
        self.client.during = None
        self.assertEqual(g.terms, [CAT, DOG])
        self.assertTrue(g.pending)
        self.assertEqual(Glossary(self.path).terms, [CAT, DOG])

    def test_other_account_does_not_use_the_old_id(self):
        g = self.synced(CAT)
        other = FakeClient("two:fx")
        other.created = 10
        other.fail["create"] = [DeepLError("x", 500)]
        with self.assertRaises(DeepLError):
            g.sync(other)
        self.assertEqual((g.pending, g.request_id), (True, ""))
        g.sync(other)
        self.assertEqual([c[0] for c in other.take()], ["create", "create"])
        self.assertEqual(g.request_id, "g11")

        g.sync(self.client)  # back to the first account: its glossary is still known
        self.assertEqual(self.client.take(), [])
        self.assertEqual(g.request_id, "g1")

    def test_save_failure_during_sync(self):
        g = self.make(CAT)
        with mock.patch.object(glossary.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(DeepLError, "kaydedilemedi"):
                g.sync(self.client)

    def test_change_after_returning_to_a_synced_account_is_recorded(self):
        g = self.synced(CAT)
        g.sync(FakeClient("two:fx"))
        g.add(DOG)
        g.use_key("one:fx")
        before = g.revision
        g.sync(self.client)
        self.assertEqual([c[0] for c in self.client.take()], ["replace"])
        self.assertGreater(g.revision, before)
        again = Glossary(self.path)
        again.use_key("one:fx")
        self.assertFalse(again.pending)

    def test_every_remote_change_counts_even_if_a_later_step_fails(self):
        g = self.synced(CAT, HAUS)
        g.add(DOG)
        g.remove(HAUS)
        before = g.revision
        self.client.fail["delete_dictionary"] = [DeepLError("x", 500)]
        with self.assertRaises(DeepLError):
            g.sync(self.client)
        self.assertGreater(g.revision, before)


class AccountTest(GlossaryTest):
    def test_use_key_switches_at_once_and_stays_offline(self):
        g = self.synced(CAT)
        before = g.revision
        g.use_key(" one:fx\n")  # the same account, as DeepLClient sees it
        self.assertEqual((g.request_id, g.pending, g.revision), ("g1", False, before))
        g.use_key("two:fx")
        self.assertEqual((g.request_id, g.pending), ("", True))
        self.assertGreater(g.revision, before)
        before = g.revision
        g.use_key("one:fx")
        self.assertEqual((g.request_id, g.pending), ("g1", False))
        self.assertGreater(g.revision, before)
        self.assertEqual(self.client.take(), [])

    def test_running_sync_of_the_old_key_does_not_switch_back(self):
        g = self.make(CAT)
        g.use_key("one:fx")
        self.client.during = lambda: g.use_key("two:fx")
        g.sync(self.client)
        self.assertEqual((g.request_id, g.pending), ("", True))
        g.use_key("one:fx")  # its own record was updated all the same
        self.assertEqual((g.request_id, g.pending), ("g1", False))

    def test_late_sync_of_the_old_key_does_not_switch_back(self):
        g = self.make(CAT)
        g.use_key("two:fx")
        g.sync(self.client)  # started with the old key, but ran only now
        self.assertEqual((g.request_id, g.pending), ("", True))
        self.assertEqual(Glossary(self.path).request_id, "")


class DamagedTest(GlossaryTest):
    def spoil(self):
        """Make one term of the stored file unreadable."""
        raw = json.loads(self.path.read_text())
        raw["terms"][0] = {"source": "x"}
        self.path.write_text(json.dumps(raw))

    def test_nothing_remote_is_touched_until_the_user_changes_the_glossary(self):
        for terms in ((CAT, DOG), (CAT,)):  # some terms lost, or all of them
            with self.subTest(terms=len(terms)):
                self.path.unlink(missing_ok=True)
                self.client = FakeClient()
                self.synced(*terms)
                self.spoil()
                data = self.path.read_bytes()
                for _restart in range(2):
                    g = Glossary(self.path)
                    self.assertTrue(g.damaged)
                    g.sync(self.client)
                    self.assertEqual(self.client.take(), [])
                g.remove(HAUS)  # not there: nothing was changed
                self.assertTrue(g.damaged)
                g.add(HAUS)
                self.assertFalse(g.damaged)
                self.assertFalse(Glossary(self.path).damaged)
                g.sync(self.client)
                self.assertTrue(self.client.take())
                self.assertEqual(self.path.with_name("glossary.json.bak").read_bytes(), data)

    def test_a_synced_value_that_is_no_digest_damages_the_file(self):
        for value in (None, 5, "", "abc", "g" * 64, ["a"]):
            with self.subTest(value=value):
                self.path.unlink(missing_ok=True)
                self.client = FakeClient()
                self.synced(CAT)
                raw = json.loads(self.path.read_text())
                next(iter(raw["accounts"].values()))["synced"] = {"EN-TR": value}
                self.path.write_text(json.dumps(raw))
                g = Glossary(self.path)
                self.assertTrue(g.damaged)
                g.sync(self.client)
                self.assertEqual(self.client.take(), [])

    def test_unreadable_file_stays_damaged_after_a_restart(self):
        self.path.write_bytes(b"{")
        self.assertTrue(Glossary(self.path).damaged)
        self.assertTrue(Glossary(self.path).damaged)
        self.assertEqual(self.path.with_name("glossary.json.bak").read_bytes(), b"{")

    def test_removing_a_term_ends_it_too(self):
        self.synced(CAT, DOG)
        self.spoil()
        g = Glossary(self.path)
        g.remove(DOG)
        self.assertFalse(g.damaged)

    def test_failed_change_leaves_it_damaged(self):
        self.path.write_bytes(b"{")
        g = Glossary(self.path)
        with mock.patch.object(glossary.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(GlossaryError):
                g.add(CAT)
        self.assertTrue(g.damaged)

    def test_a_file_that_cannot_be_set_aside_is_not_overwritten(self):
        self.path.write_bytes(b"{")
        with mock.patch.object(glossary.os, "replace", side_effect=OSError("no")):
            self.assertTrue(Glossary(self.path).damaged)
        self.assertEqual(self.path.read_bytes(), b"{")

    def test_a_good_file_is_not_damaged(self):
        self.assertFalse(self.make(CAT).damaged)
        self.assertFalse(Glossary(self.path).damaged)


if __name__ == "__main__":
    unittest.main()
