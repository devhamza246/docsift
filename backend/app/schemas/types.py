import datetime as dt
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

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
    tax: Decimal | None = None
    total: Decimal | None = None


class ReceiptData(BaseModel):
    merchant: str | None = None
    date: dt.date | None = None
    currency: str | None = None
    line_items: list[LineItem] | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    payment_method: str | None = None


class AgreementData(BaseModel):
    parties: list[str] | None = None
    effective_date: dt.date | None = None
    term: str | None = None
    auto_renew: bool | None = None
    payment_terms: str | None = None
    termination_notice: str | None = None
    governing_law: str | None = None
    total_fees: Decimal | None = None
