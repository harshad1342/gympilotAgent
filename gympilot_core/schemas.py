import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class RegisterGym(BaseModel):
    gym: str
    email: str
    password: str


class Login(BaseModel):
    email: str
    password: str
    code: str = ""


class PaymentDetails(BaseModel):
    method: Literal["cash", "upi"] = "cash"
    upi_id: str = Field(default="", max_length=128)
    upi_app: Literal["", "google_pay", "phonepe", "paytm", "other"] = ""
    transaction_id: str = Field(default="", max_length=128)

    @field_validator("upi_id", "transaction_id")
    @classmethod
    def trim_receipt_fields(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_payment_details(self):
        if self.method == "upi" and (not self.upi_id.strip() or not self.transaction_id.strip()):
            raise ValueError("UPI payments require the payer UPI ID and transaction ID")
        if self.method == "upi" and getattr(self,"amount",1)==0:
            raise ValueError("Enter the amount received for a UPI payment")
        if self.method == "cash" and (self.upi_id.strip() or self.transaction_id.strip() or self.upi_app):
            raise ValueError("UPI details can only be supplied for a UPI payment")
        return self


class MemberCreate(PaymentDetails):
    name: str
    phone: str
    plan: str
    amount: int = Field(default=0, ge=0)
    join_date: dt.date | None = None
    consent_wa: bool = False
    consent_call: bool = False


class PaymentRecord(PaymentDetails):
    plan: str
    amount: int = Field(ge=1)


class GymSettings(BaseModel):
    wa_on: bool
    call_on: bool
    paused: bool
    q_start: int
    q_end: int
    inactive_days: int
    # v6 (optional so older clients keep working): nightly report switch and recipient override
    report_on: bool | None = None
    report_email: str | None = Field(default=None, max_length=255)
    report_phone: str | None = Field(default=None, max_length=20)
    google_sheet_id: str | None = Field(default=None, max_length=200)


class MemberResponse(BaseModel):
    """A call outcome / reason a member gave for not coming, logged by the gym team."""

    reason: str = Field(default="", max_length=40)
    note: str = Field(default="", max_length=300)






class PlanCreate(BaseModel):
    """A plan is sold for ONE billing cycle at ONE price: a monthly plan or a yearly plan."""
    name: str = Field(min_length=1, max_length=80)
    billing_cycle: Literal["monthly", "yearly"] = "monthly"
    price: int = Field(ge=1, le=10_000_000)   # price of one billing period, in rupees


class PlanUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    price: int = Field(ge=1, le=10_000_000)   # the billing cycle of an existing plan cannot be changed


class SubscriptionActivation(BaseModel):
    plan_id: int
    months: int | None = Field(default=None, ge=1, le=36)   # None = the plan's own period (1 or 12 months)


class GymActivation(BaseModel):
    """Manual activation by the public gym ID that owners and the platform team use, e.g. GYM-10003."""
    gym_id: str = Field(min_length=1, max_length=32)
    plan_id: int
    months: int | None = Field(default=None, ge=1, le=36)


class SubscriptionCheckout(BaseModel):
    plan_id: int
    billing_cycle: Literal["monthly", "yearly"] | None = None   # optional: the plan decides its own cycle


class PlanRequest(BaseModel):
    plan_id: int


class MemberImport(BaseModel):
    csv: str
    confirm: bool = False


class PhoneInput(BaseModel):
    phone: str


class OtpVerification(BaseModel):
    phone: str
    otp: str


class ScanApproval(BaseModel):
    session: str


class SupportTicketCreate(BaseModel):
    subject: str
    description: str


class SupportTicketReply(BaseModel):
    body: str


class SupportTicketUpdate(BaseModel):
    status: str
    priority: str


class GymMemberTicketCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=5000)


class GymMemberTicketReply(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


class GymMemberTicketStatus(BaseModel):
    status: Literal["OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED"]








class StaffCreate(BaseModel):
    email: str
    password: str
    perms: list[str]


class PlatformStaffCreate(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=12, max_length=128)
    role: Literal["Support", "Operations", "Billing", "Auditor"]


class BranchCreate(BaseModel):
    name: str
    address: str = ""


class BranchAssignment(BaseModel):
    branch_id: int


class PasswordResetRequest(BaseModel):
    email: str


class PasswordReset(BaseModel):
    token: str
    password: str


class MemberOtpRequest(BaseModel):
    public_id: str
    phone: str


class MemberOtpVerify(BaseModel):
    public_id: str
    phone: str
    otp: str


class MfaCode(BaseModel):
    code: str


class EmailVerification(BaseModel):
    token: str


class AssistantQuestion(BaseModel):
    question: str


class MonthlyReportRequest(BaseModel):
    month: str | None = None
    force: bool = False


class ReportMailConfig(BaseModel):
    host: str
    port: int = 587
    username: str
    password: str
    from_addr: str


class WhatsAppConfig(BaseModel):
    phone_number_id: str
    token: str
    template: str = "gym_alert"


class GymProfileUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    owner_name: str = Field(default="", max_length=120)
    contact_phone: str = Field(default="", max_length=32)
    contact_email: str = Field(default="", max_length=255)
    address: str = Field(default="", max_length=300)
    city: str = Field(default="", max_length=100)
    state: str = Field(default="", max_length=100)
    postal_code: str = Field(default="", max_length=20)
    website: str = Field(default="", max_length=255)
    opening_hours: str = Field(default="", max_length=500)
