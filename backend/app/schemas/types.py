import datetime as dt
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

DocType = Literal["invoice", "receipt", "agreement"]


class LineItem(BaseModel):
    description: str
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal


class InvoiceData(BaseModel):
    vendor: str | None = None
    customer: str | None = None
    invoice_number: str | None = None
    issue_date: dt.date | None = None
    due_date: dt.date | None = None
    currency: str | None = None
    line_items: list[LineItem] | None = None
    subtotal: Decimal | None = None
    discount: Decimal | None = Field(
        None,
        description=(
            "Total taken off the bill (discounts, coupons, reductions, rounding down), as a positive number. Not one "
            "that is already a line item, not amounts already paid, and not savings that are only mentioned because the prices already include them. "
            "If there are several, their sum; evidence then quotes each printed line, joined with ' | '."
        ),
    )
    fees: Decimal | None = Field(
        None,
        description=(
            "Total of extra charges that are neither tax nor line items (shipping, delivery, service fee, tip, rounding up). "
            "If there are several, their sum; evidence then quotes each printed line, joined with ' | '."
        ),
    )
    tax: Decimal | None = None
    total: Decimal | None = None


class ReceiptData(BaseModel):
    merchant: str | None = None
    date: dt.date | None = None
    currency: str | None = None
    line_items: list[LineItem] | None = None
    subtotal: Decimal | None = None
    discount: Decimal | None = Field(
        None,
        description=(
            "Total taken off the bill (discounts, coupons, reductions, rounding down), as a positive number. Not one "
            "that is already a line item, not amounts already paid, and not savings that are only mentioned because the prices already include them. "
            "If there are several, their sum; evidence then quotes each printed line, joined with ' | '."
        ),
    )
    fees: Decimal | None = Field(
        None,
        description=(
            "Total of extra charges that are neither tax nor line items (shipping, delivery, service fee, tip, rounding up). "
            "If there are several, their sum; evidence then quotes each printed line, joined with ' | '."
        ),
    )
    tax: Decimal | None = None
    total: Decimal | None = None
    payment_method: str | None = None


class AgreementData(BaseModel):
    parties: list[str] | None = Field(
        None, description="Names of the contracting parties only: legal names, no roles or addresses."
    )
    effective_date: dt.date | None = Field(None, description="Effective date as ISO YYYY-MM-DD.")
    term: str | None = Field(
        None,
        description='The duration only, e.g. "36 months" or "2 years"; no words like "from the Effective Date".',
    )
    auto_renew: bool | None = Field(None, description="JSON boolean true or false, not a string.")
    payment_terms: str | None = Field(None, description='Short phrase as written, e.g. "Net 30".')
    termination_notice: str | None = Field(
        None, description='The notice period only, e.g. "90 days"; no "prior written notice" wording.'
    )
    governing_law: str | None = Field(
        None,
        description=(
            'The governing jurisdiction as named in the clause, without the leading words "the laws of"; '
            'keep the jurisdiction\'s own name (keep "the" only if it is part of the name).'
        ),
    )
    total_fees: Decimal | None = Field(
        None, description="Plain decimal number without currency symbol; null if no total is stated."
    )
