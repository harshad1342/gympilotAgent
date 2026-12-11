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


class PlanCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    price: int = Field(ge=1)
    yearly_price: int = 0
    member_limit: int = Field(ge=1)


class SubscriptionActivation(BaseModel):
    plan_id: int
    months: int = Field(default=1, ge=1, le=36)


class SubscriptionCheckout(BaseModel):
    plan_id: int
    billing_cycle: Literal["monthly", "yearly"]


class MemberImport(BaseModel):
    csv: str
    confirm: bool = False


class PublicJoin(BaseModel):
    name: str
    phone: str
    plan: str = "Monthly"
    cw: bool = False
    cc: bool = False


class EnquiryApproval(BaseModel):
    amount: int = 0


class PhoneInput(BaseModel):
    phone: str


class OtpVerification(BaseModel):
    phone: str
    otp: str


class ScanApproval(BaseModel):
    session: str


class SheetConfig(BaseModel):
    sheet_id: str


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


class N8nJobCallback(BaseModel):
    job_id: int
    status: str
    error: str = ""
    provider_id: str = ""


class N8nEventIn(BaseModel):
    event_id: str = Field(min_length=16, max_length=64)
    public_id: str = Field(min_length=1, max_length=40)
    event_type: str = Field(alias="type", min_length=1, max_length=80)
    member_id: int | None = Field(default=None, ge=1)
    member: str = Field(default="", max_length=160)
    phone: str = Field(default="", max_length=32)
    detail: str = Field(default="", max_length=500)


class N8nOptOut(BaseModel):
    public_id: str
    phone: str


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
