"""Fixture definitions: FixtureDef, per-fixture spec YAML, default fills and expected read-backs.

Synthetic AcroForm fixtures for the forms domain.

Every PDF, name, label and value here is invented. PDFs are built with
PyMuPDF (imported lazily inside functions) so importing this module is free.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tests.forms_tests.fixtures_pdf import (
    _doc_comb,
    _doc_flat,
    _doc_option,
    _doc_radio,
    _doc_shared,
    _doc_stride,
    _doc_swapped,
    _doc_xfa,
    _doc_zero,
)


@dataclass(frozen=True)
class FixtureDef:
    """One synthetic form: template builder, form id and the spec/fill texts."""

    name: str
    form: str
    builder: Any
    spec: str
    fill: dict[str, Any]


SPEC_FLAT = """\
form: sample-claim
template:
  path: @TEMPLATE@
  sha256: @SHA@
match: full
fields:
  member_name: {pdf: lastName, kind: text, font: 9, required: true, max_len: 30}
  member_id: {pdf: certNumber, kind: comb, length: 8, font: 10, required: true}
  tax_id: {pdf: "1.taxid.{part}", kind: split, widths: [3, 2, 4], charset: digits, font: 9}
  claimant_dob: {pdf: "4.DOB.{part}", kind: date-split, parts: [year, month, day], font: 7, required: true}
  signed_on: {pdf: "5.date", kind: date, order: ymd, sep: "-", font: 8}
  total: {pdf: "3.total_claimed.5", kind: money, decimals: 2, thousands: ",", font: 8, required: true}
  plan_paid: {pdf: "3.plan_paid", kind: money, decimals: 2, font: 8}
  balance: {pdf: "3.balance", kind: money, decimals: 2, allow_negative: true, negative: paren, font: 8}
  refund: {pdf: "6.refund.{part}", kind: money, split: dollars_cents, decimals: 2, font: 8}
  other_plan:
    kind: choice
    required: true
    options:
      "yes": {label: "Yes", pdf: "2.other_plan_yes"}
      "no": {label: "No", pdf: "2.other_plan_no"}
  relationship:
    pdf: "2.relationship"
    kind: choice
    options:
      self: {label: "Self", on: "Choice1"}
      spouse: {label: "Spouse", on: "Choice2"}
  agree: {pdf: "7.agree", kind: checkbox, label: "Agree"}
  plan_name: {pdf: otherPlanName, kind: text, max_len: 25, required_if: {when: other_plan, is: "yes"}}
  item_count: {pdf: "3.item_count", kind: integer, max_digits: 2}
tables:
  items:
    slots: 3
    min_rows: 1
    unused_slots: clear
    row:
      date: {pdf: "3.item_date.{i}", kind: date, order: ymd, sep: "-", font: 8, required: true}
      amount: {pdf: "3.total_claimed.{i}", kind: money, decimals: 2, font: 8, required: true}
ignore:
  - signature
  - ClearData
  - {prefix: "office_use."}
rules:
  - sum: {of: items.amount, equals: total}
  - sum: {of: [plan_paid, balance], equals: total}
  - difference: {a: total, minus: [plan_paid], equals: balance}
  - count: {of: items, equals: item_count}
"""

SPEC_XFA = """\
form: xfa-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
match: short
fields:
  first: {pdf: "Page1[0].f1_14[0]", kind: text, max_len: 10}
  second: {pdf: "Page2[0].f1_14[0]", kind: text, max_len: 10}
  third: {pdf: "f1_15[0]", kind: text, max_len: 10}
"""

SPEC_COMB = """\
form: comb-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  member_id: {pdf: member_id, kind: comb, length: 8, required: true, font: 10}
  note: {pdf: note, kind: text, max_len: 8}
"""

SPEC_RADIO = """\
form: radio-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  pay_method:
    pdf: pay_method
    kind: choice
    required: true
    options:
      cash: {label: "Cash", on: "c1"}
      card: {label: "Card", on: "c2"}
      cheque: {label: "Cheque", on: "c3"}
"""

SPEC_SWAPPED = """\
form: swapped-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  consent:
    pdf: consent
    kind: choice
    required: true
    options:
      "yes": {label: "Yes"}
      "no": {label: "No"}
"""

SPEC_STRIDE = """\
form: stride-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  title: {pdf: form_title, kind: text, max_len: 16}
tables:
  lines:
    slots: 3
    stride: 8
    unused_slots: clear
    row:
      code: {pdf: "f1_{f:02}[0]", base: 3, kind: text, max_len: 6, font: 8}
      fee: {slot_pdf: ["fee_a", "fee_b", "fee_c2"], kind: money, decimals: 2, font: 8}
"""

SPEC_ZERO = """\
form: zero-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  title: {pdf: title, kind: text, max_len: 20}
"""

SPEC_OPTION = """\
form: option-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  delivery:
    kind: choice
    required: true
    options:
      mail: {label: "Mail", pdf: opt_mail}
      pickup: {label: "Pickup", pdf: opt_pickup}
      courier: {label: "Courier", pdf: opt_courier}
"""

SPEC_SHARED = """\
form: shared-sample
template:
  path: @TEMPLATE@
  sha256: @SHA@
fields:
  agree:
    kind: choice
    required: true
    options:
      "yes": {label: "Yes", pdf: yn_yes}
      "no": {label: "No", pdf: yn_no}
ignore:
  - third_box
"""

FLAT_FILL: dict[str, Any] = {
    "form": "sample-claim",
    "values": {
        "member_name": "Testperson",
        "member_id": "AB123456",
        "tax_id": "000-11-2222",
        "claimant_dob": "1990-02-03",
        "signed_on": "2026-01-15",
        "total": "1200.50",
        "plan_paid": "1000.00",
        "balance": "200.50",
        "refund": "12.34",
        "other_plan": "no",
        "relationship": "self",
        "agree": "yes",
        "item_count": "2",
    },
    "tables": {
        "items": [
            {"date": "2026-01-02", "amount": "400.25"},
            {"date": "2026-01-09", "amount": "800.25"},
        ]
    },
    "attachments": ["receipts/receipt-1.pdf", "receipts/receipt-2.pdf"],
}

FIXTURES: dict[str, FixtureDef] = {
    "flat": FixtureDef("flat", "sample-claim", _doc_flat, SPEC_FLAT, FLAT_FILL),
    "xfa": FixtureDef(
        "xfa",
        "xfa-sample",
        _doc_xfa,
        SPEC_XFA,
        {"form": "xfa-sample", "values": {"first": "alpha", "second": "bravo", "third": "charlie"}},
    ),
    "comb": FixtureDef(
        "comb",
        "comb-sample",
        _doc_comb,
        SPEC_COMB,
        {"form": "comb-sample", "values": {"member_id": "AB123456", "note": "short"}},
    ),
    "radio": FixtureDef(
        "radio",
        "radio-sample",
        _doc_radio,
        SPEC_RADIO,
        {"form": "radio-sample", "values": {"pay_method": "card"}},
    ),
    "swapped": FixtureDef(
        "swapped",
        "swapped-sample",
        _doc_swapped,
        SPEC_SWAPPED,
        {"form": "swapped-sample", "values": {"consent": "yes"}},
    ),
    "stride": FixtureDef(
        "stride",
        "stride-sample",
        _doc_stride,
        SPEC_STRIDE,
        {
            "form": "stride-sample",
            "values": {"title": "Stride test"},
            "tables": {"lines": [{"code": "A1", "fee": "50.00"}, {"code": "B2", "fee": "7.50"}]},
        },
    ),
    "zero": FixtureDef(
        "zero",
        "zero-sample",
        _doc_zero,
        SPEC_ZERO,
        {"form": "zero-sample", "values": {"title": "Nothing"}},
    ),
    "option": FixtureDef(
        "option",
        "option-sample",
        _doc_option,
        SPEC_OPTION,
        {"form": "option-sample", "values": {"delivery": "pickup"}},
    ),
    "shared": FixtureDef(
        "shared",
        "shared-sample",
        _doc_shared,
        SPEC_SHARED,
        {"form": "shared-sample", "values": {"agree": "no"}},
    ),
}
FIXTURE_NAMES = tuple(FIXTURES)

# What the default flat fill must read back as, keyed by PDF field name.
EXPECTED_FLAT_TEXT: dict[str, str] = {
    "lastName": "Testperson",
    "certNumber": "AB123456",
    "1.taxid.1": "000",
    "1.taxid.2": "11",
    "1.taxid.3": "2222",
    "4.DOB.year": "1990",
    "4.DOB.month": "02",
    "4.DOB.day": "03",
    "5.date": "2026-01-15",
    "3.total_claimed.5": "1,200.50",
    "3.plan_paid": "1000.00",
    "3.balance": "200.50",
    "6.refund.dollars": "12",
    "6.refund.cents": "34",
    "3.item_count": "2",
    "3.item_date.0": "2026-01-02",
    "3.total_claimed.0": "400.25",
    "3.item_date.1": "2026-01-09",
    "3.total_claimed.1": "800.25",
}
FLAT_UNUSED_SLOT_FIELDS = ("3.item_date.2", "3.total_claimed.2")
