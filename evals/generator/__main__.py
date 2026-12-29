"""CLI: python -m evals.generator --seed 7 --out evals/dataset"""

import argparse
import json
import random
from pathlib import Path

from evals.generator.render import render_pdf
from evals.generator.scan import to_scan
from evals.generator.templates import TEMPLATES
from evals.generator.truth import random_truth, with_extras

COUNTS = {"invoice": ("inv", 14), "receipt": ("rcpt", 13), "agreement": ("agr", 13)}

# Documents with discounts, fees and details that no field holds. Added after the 40 above, whose files stay as they are.
EXTRAS = [
    {
        "id": "inv-101", "type": "invoice", "template": TEMPLATES["invoice"][0].name, "scanned": False,
        "adjustments": [("discount", "Loyalty discount", "125.00"), ("fees", "Shipping and handling", "48.50"),
                        ("discount", "Volume rebate", "30.00")],
        "details": [
            ("Purchase order", "PO-77-4410"), ("Your contact", "Odalys Fennimore, extension 214"),
            ("Account reference", "CUST-009182"), ("Delivery note", "DN 5530 of the north warehouse"),
            ("Remarks", "Leave parcels at gate 3"),
        ],
    },
    {
        "id": "rcpt-101", "type": "receipt", "template": TEMPLATES["receipt"][0].name, "scanned": True,
        "adjustments": [("discount", "Member discount", "12.00"), ("discount", "Coupon", "3.00"), ("fees", "Service fee", "1.00")],
        "details": [
            ("Cashier", "Tobias W."), ("Register", "POS 04"), ("Member number", "M-0032178"),
            ("Card", "ending in 0000"), ("Returns", "within 14 days"),
        ],
    },
    {
        "id": "agr-101", "type": "agreement", "template": TEMPLATES["agreement"][0].name, "scanned": False,
        "adjustments": [],
        "details": [
            ("Contract number", "SA-2207-B"), ("Deposit", "refundable, 2,500.00"), ("Notices", "in writing to Gantry Road 12"),
        ],
    },
]


def plan() -> list[tuple[str, str]]:
    """(id, type) for the 40 random documents, sorted by id."""
    return sorted((f"{prefix}-{i:03d}", t) for t, (prefix, n) in COUNTS.items() for i in range(1, n + 1))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m evals.generator")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", type=Path, default=Path("evals/dataset"))
    args = ap.parse_args(argv)
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    # Each template is used evenly per type, in a seeded shuffled order so that scans
    # (every 4th document) do not line up with a single template.
    queues = {}
    for t, (_, n) in COUNTS.items():
        queue = [TEMPLATES[t][i % len(TEMPLATES[t])] for i in range(n)]
        random.Random(f"{args.seed}:{t}").shuffle(queue)
        queues[t] = queue
    manifest, seen = [], {t: 0 for t in COUNTS}
    for idx, (doc_id, doc_type) in enumerate(plan()):
        rng = random.Random(f"{args.seed}:{doc_id}")
        tpl = queues[doc_type][seen[doc_type]]
        seen[doc_type] += 1
        truth = random_truth(doc_type, rng, currency=tpl.currency)
        pdf = render_pdf(doc_type, truth, tpl.name, rng)
        scanned = (idx + 1) % 4 == 0
        if scanned:
            pdf = to_scan(pdf, rng)
        (out / f"{doc_id}.pdf").write_bytes(pdf)
        (out / f"{doc_id}.json").write_text(json.dumps(truth, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        manifest.append({"id": doc_id, "type": doc_type, "source": "synthetic", "scanned": scanned,
                         "template": tpl.name, "file": f"{doc_id}.pdf", "truth": f"{doc_id}.json"})
    for x in EXTRAS:
        doc_id, doc_type = x["id"], x["type"]
        rng = random.Random(f"{args.seed}:{doc_id}")
        currency = next(t.currency for t in TEMPLATES[doc_type] if t.name == x["template"])
        truth = with_extras(random_truth(doc_type, rng, currency=currency), x["adjustments"], x["details"])
        pdf = render_pdf(doc_type, truth, x["template"], rng, x["adjustments"])
        if x["scanned"]:
            pdf = to_scan(pdf, rng)
        (out / f"{doc_id}.pdf").write_bytes(pdf)
        (out / f"{doc_id}.json").write_text(json.dumps(truth, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        manifest.append({"id": doc_id, "type": doc_type, "source": "synthetic", "scanned": x["scanned"],
                         "template": x["template"], "file": f"{doc_id}.pdf", "truth": f"{doc_id}.json"})
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(manifest)} documents to {out}")


if __name__ == "__main__":
    main()
