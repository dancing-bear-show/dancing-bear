"""forms.attachments: page hashes follow inherited and indirect /XObject resources."""

from __future__ import annotations

import hashlib
import unittest
from pathlib import Path

from forms.attachments import page_hash
from tests.forms_tests.fixtures_build import make_attachment
from tests.forms_tests.fixtures_case import FormsCase


class AttachmentCase(FormsCase):
    def image_doc(self, tag: str = "a"):
        """A one-page document holding one image XObject (text-free content)."""
        import pymupdf

        path = make_attachment(Path(self.tmpdir) / f"{tag}.pdf", image=True, tag=tag)
        doc = pymupdf.open(str(path))
        self.addCleanup(doc.close)
        return doc

    def resources_xref(self, doc) -> int:
        """The page's /Resources object (the writer stores it indirectly)."""
        kind, value = doc.xref_get_key(doc[0].xref, "Resources")
        self.assertEqual(kind, "xref")
        return int(value.split()[0])

    def xobject_dict(self, doc) -> str:
        kind, value = doc.xref_get_key(self.resources_xref(doc), "XObject")
        self.assertEqual(kind, "dict")
        return value

    def set_xobject(self, doc, value: str) -> None:
        """Replace the page's /Resources with one holding only ``/XObject value``."""
        doc.update_object(self.resources_xref(doc), f"<</XObject {value}>>")

    def image_ref(self, xobjects: str) -> int:
        import re

        match = re.search(r"/[^\s/<>]+\s+(\d+)\s+0\s+R", xobjects)
        self.assertIsNotNone(match, xobjects)
        return int(match.group(1)) if match else 0

    @staticmethod
    def contents_sha(page) -> str:
        return hashlib.sha256(page.read_contents()).hexdigest()


class TestInheritedResources(AttachmentCase):
    def inherit(self, doc) -> None:
        """Move the page's /Resources up to its /Parent /Pages node."""
        page = doc[0]
        resources = doc.xref_get_key(page.xref, "Resources")[1]
        parent = int(doc.xref_get_key(page.xref, "Parent")[1].split()[0])
        doc.xref_set_key(parent, "Resources", resources)
        doc.xref_set_key(page.xref, "Resources", "null")
        self.assertEqual(doc.xref_get_key(page.xref, "Resources")[0], "null")

    def test_inherited_resources_hash_like_direct_ones(self):
        direct, inherited = self.image_doc("a"), self.image_doc("a")
        self.inherit(inherited)
        self.assertEqual(page_hash(inherited[0]), page_hash(direct[0]))

    def test_inherited_xobject_is_hashed_not_skipped(self):
        doc = self.image_doc("a")
        self.inherit(doc)
        self.assertNotEqual(page_hash(doc[0]), self.contents_sha(doc[0]))

    def test_inherited_images_still_distinguish_pages(self):
        first, second = self.image_doc("a"), self.image_doc("b")
        self.inherit(first)
        self.inherit(second)
        self.assertEqual(first[0].read_contents(), second[0].read_contents())
        self.assertNotEqual(page_hash(first[0]), page_hash(second[0]))


class TestIndirectXObject(AttachmentCase):
    def test_xobject_dict_stored_as_its_own_object_hashes_like_an_inline_one(self):
        inline, indirect = self.image_doc("a"), self.image_doc("a")
        page = indirect[0]
        holder = indirect.get_new_xref()
        indirect.update_object(holder, self.xobject_dict(indirect))
        self.set_xobject(indirect, f"{holder} 0 R")
        kind = indirect.xref_get_key(self.resources_xref(indirect), "XObject")[0]
        self.assertEqual(kind, "xref")
        self.assertEqual(page_hash(page), page_hash(inline[0]))

    def test_indirect_xobject_still_distinguishes_images(self):
        docs = [self.image_doc("a"), self.image_doc("b")]
        for doc in docs:
            holder = doc.get_new_xref()
            doc.update_object(holder, self.xobject_dict(doc))
            self.set_xobject(doc, f"{holder} 0 R")
        self.assertNotEqual(page_hash(docs[0][0]), page_hash(docs[1][0]))


class TestEmptyXObject(AttachmentCase):
    def test_empty_xobject_dict_hashes_the_content_stream_only(self):
        doc = self.image_doc("a")
        self.set_xobject(doc, "<<>>")
        self.assertEqual(page_hash(doc[0]), self.contents_sha(doc[0]))

    def test_non_dict_xobject_hashes_the_content_stream_only(self):
        doc = self.image_doc("a")
        self.set_xobject(doc, "5")
        self.assertEqual(doc.xref_get_key(self.resources_xref(doc), "XObject")[0], "int")
        self.assertEqual(page_hash(doc[0]), self.contents_sha(doc[0]))

    def test_a_page_without_images_hashes_the_content_stream_only(self):
        import pymupdf

        doc = pymupdf.open()
        self.addCleanup(doc.close)
        doc.new_page().insert_text((24, 60), "plain", fontsize=11)
        self.assertEqual(page_hash(doc[0]), self.contents_sha(doc[0]))


class TestSharedXObject(AttachmentCase):
    def test_an_xobject_used_under_two_names_is_hashed_once(self):
        doc = self.image_doc("a")
        page = doc[0]
        ref = self.image_ref(self.xobject_dict(doc))
        self.set_xobject(doc, f"<</A {ref} 0 R /B {ref} 0 R>>")
        stream = doc.xref_stream(ref)
        self.assertTrue(stream)
        expected = hashlib.sha256(page.read_contents() + b"/A" + stream + b"/B").hexdigest()
        self.assertEqual(page_hash(page), expected)

    def test_two_pages_sharing_nothing_hash_independently(self):
        first, second = self.image_doc("a"), self.image_doc("b")
        self.assertNotEqual(page_hash(first[0]), page_hash(second[0]))


if __name__ == "__main__":
    unittest.main()
