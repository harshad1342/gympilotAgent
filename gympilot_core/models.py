import datetime as dt

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped

from .database import Base, col, now


class Gym(Base):
    __tablename__ = "gyms"

    id: Mapped[int] = col(Integer, primary_key=True)
    public_id: Mapped[str] = col(String, default="")
    name: Mapped[str] = col()
    seq: Mapped[int] = col(Integer, default=0)
    wa_on: Mapped[bool] = col(Boolean, default=True)
    call_on: Mapped[bool] = col(Boolean, default=True)
    paused: Mapped[bool] = col(Boolean, default=False)
    suspended: Mapped[bool] = col(Boolean, default=False)
    q_start: Mapped[int] = col(Integer, default=9)
    q_end: Mapped[int] = col(Integer, default=20)
    inactive_days: Mapped[int] = col(Integer, default=7)
    call_limit: Mapped[int] = col(Integer, default=200)
    # v6: nightly owner report. Empty report_email means "use the owner's login email".
    report_on: Mapped[bool] = col(Boolean, default=True, server_default="1")
    report_email: Mapped[str] = col(String, default="", server_default="")
    # Owner WhatsApp number (91XXXXXXXXXX) for the nightly summary. Empty = not sent.
    report_phone: Mapped[str] = col(String, default="", server_default="")
    google_sheet_id: Mapped[str] = col(String, default="", server_default="")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int | None] = col(Integer, ForeignKey("gyms.id"), nullable=True)
    email: Mapped[str] = col(unique=True)
    pw: Mapped[str] = col()
    role: Mapped[str] = col(default="OWNER")


class Member(Base):
    __tablename__ = "members"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    code: Mapped[str] = col()
    name: Mapped[str] = col()
    phone: Mapped[str] = col()
    plan: Mapped[str] = col()
    amount: Mapped[int] = col(Integer, default=0)
    join_date: Mapped[dt.date] = col(Date)
    expiry: Mapped[dt.date] = col(Date)
    last_visit: Mapped[dt.date | None] = col(Date, nullable=True)
    consent_wa: Mapped[bool] = col(Boolean, default=False)
    consent_call: Mapped[bool] = col(Boolean, default=False)
    opted_out: Mapped[bool] = col(Boolean, default=False)
    # v6: last time the member answered us (WhatsApp reply, IVR key, or a call outcome logged by staff).
    last_response_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)
    last_response_text: Mapped[str] = col(String, default="", server_default="")
    language: Mapped[str] = col(String, default="", server_default="")  # hi / gu / en


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (Index("uq_payments_transaction_id", "transaction_id", unique=True),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    member_id: Mapped[int] = col(Integer, ForeignKey("members.id"))
    amount: Mapped[int] = col(Integer)
    method: Mapped[str] = col(default="cash")
    upi_id: Mapped[str] = col(default="")
    upi_app: Mapped[str] = col(default="")
    transaction_id: Mapped[str | None] = col(String, nullable=True)
    paid_on: Mapped[dt.date] = col(Date)


class Attendance(Base):
    __tablename__ = "attendance"
    __table_args__ = (UniqueConstraint("member_id", "day"),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    member_id: Mapped[int] = col(Integer, ForeignKey("members.id"))
    day: Mapped[dt.date] = col(Date)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("gym_id", "key"),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    member_id: Mapped[int] = col(Integer, ForeignKey("members.id"))
    kind: Mapped[str] = col()
    purpose: Mapped[str] = col()
    ref: Mapped[str] = col()
    key: Mapped[str] = col()
    text: Mapped[str] = col()
    status: Mapped[str] = col(default="PENDING")
    provider: Mapped[str] = col(default="")
    tries: Mapped[int] = col(Integer, default=0)
    error: Mapped[str] = col(default="")
    run_at: Mapped[dt.datetime] = col(DateTime, default=now)
    created: Mapped[dt.datetime] = col(DateTime, default=now)
    dispatch_started_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)
    dispatched_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)
    provider_status: Mapped[str] = col(default="")
    duration: Mapped[int | None] = col(Integer, nullable=True)  # call seconds, from Exotel


class StaffPerm(Base):
    __tablename__ = "staff_perms"

    id: Mapped[int] = col(Integer, primary_key=True)
    user_id: Mapped[int] = col(Integer, unique=True)
    perms: Mapped[str] = col(default="")


class PlatformStaffPerm(Base):
    __tablename__ = "platform_staff_perms"

    id: Mapped[int] = col(Integer, primary_key=True)
    user_id: Mapped[int] = col(Integer, ForeignKey("users.id"), unique=True)
    role: Mapped[str] = col()
    perms: Mapped[str] = col(default="")


class Notif(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, index=True)
    kind: Mapped[str] = col(default="INFO")
    text: Mapped[str] = col()
    read: Mapped[bool] = col(Boolean, default=False)
    created: Mapped[dt.datetime] = col(DateTime, default=now)


class Qr(Base):
    __tablename__ = "qr_tokens"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, index=True)
    token: Mapped[str] = col(unique=True)
    active: Mapped[bool] = col(Boolean, default=True)


class Otp(Base):
    __tablename__ = "otps"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, index=True)
    phone: Mapped[str] = col()
    code: Mapped[str] = col()
    exp: Mapped[dt.datetime] = col(DateTime)
    tries: Mapped[int] = col(Integer, default=0)


class SubPlan(Base):
    __tablename__ = "sub_plans"

    id: Mapped[int] = col(Integer, primary_key=True)
    name: Mapped[str] = col()
    # v9: a plan has ONE billing cycle ("monthly" or "yearly") and ONE price for that cycle.
    price: Mapped[int] = col(Integer)
    member_limit: Mapped[int] = col(Integer)   # legacy, always 0 (= unlimited)
    billing_cycle: Mapped[str] = col(String, default="monthly", server_default="monthly")


class GymSub(Base):
    __tablename__ = "gym_subs"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, unique=True)
    plan_id: Mapped[int | None] = col(Integer, nullable=True)
    ends: Mapped[dt.date] = col(Date)


class GymProfile(Base):
    __tablename__ = "gym_profiles"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), unique=True, index=True)
    owner_name: Mapped[str] = col(default="")
    contact_phone: Mapped[str] = col(default="")
    contact_email: Mapped[str] = col(default="")
    address: Mapped[str] = col(default="")
    city: Mapped[str] = col(default="")
    state: Mapped[str] = col(default="")
    postal_code: Mapped[str] = col(default="")
    website: Mapped[str] = col(default="")
    opening_hours: Mapped[str] = col(default="")


class AnnualPlanPrice(Base):
    __tablename__ = "annual_plan_prices"

    id: Mapped[int] = col(Integer, primary_key=True)
    plan_id: Mapped[int] = col(Integer, ForeignKey("sub_plans.id"), unique=True, index=True)
    price: Mapped[int] = col(Integer, default=0)


class SubscriptionPayment(Base):
    __tablename__ = "subscription_payments"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    plan_id: Mapped[int] = col(Integer, ForeignKey("sub_plans.id"))
    billing_cycle: Mapped[str] = col(default="monthly")
    months: Mapped[int] = col(Integer)
    amount_paise: Mapped[int] = col(Integer)
    reference_id: Mapped[str] = col(unique=True)
    gateway_link_id: Mapped[str | None] = col(nullable=True, unique=True)
    gateway_order_id: Mapped[str | None] = col(nullable=True, unique=True)
    gateway_payment_id: Mapped[str] = col(default="")
    status: Mapped[str] = col(default="CREATING", index=True)
    created_at: Mapped[dt.datetime] = col(DateTime, default=now)
    paid_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = col(Integer, primary_key=True)
    actor_user_id: Mapped[int | None] = col(Integer, ForeignKey("users.id"), nullable=True, index=True)
    actor_role: Mapped[str] = col(default="SYSTEM")
    gym_id: Mapped[int | None] = col(Integer, ForeignKey("gyms.id"), nullable=True, index=True)
    action: Mapped[str] = col(index=True)
    entity: Mapped[str] = col()
    entity_id: Mapped[str] = col(default="")
    before_json: Mapped[str] = col(default="{}")
    after_json: Mapped[str] = col(default="{}")
    created_at: Mapped[dt.datetime] = col(DateTime, default=now, index=True)


class IntegrationEvent(Base):
    __tablename__ = "integration_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_integration_events_event_id"),
        Index("ix_integration_events_gym_created", "gym_id", "created_at"),
    )

    id: Mapped[int] = col(Integer, primary_key=True)
    event_id: Mapped[str] = col(String(64))
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"))
    member_id: Mapped[int | None] = col(Integer, ForeignKey("members.id"), nullable=True)
    event_type: Mapped[str] = col(String(80))
    member_name: Mapped[str] = col(default="")
    phone: Mapped[str] = col(default="")
    detail: Mapped[str] = col(default="")
    created_at: Mapped[dt.datetime] = col(DateTime, default=now)


class Branch(Base):
    __tablename__ = "branches"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, index=True)
    name: Mapped[str] = col()
    address: Mapped[str] = col(default="")


class MemberBranch(Base):
    __tablename__ = "member_branch"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, index=True)
    member_id: Mapped[int] = col(Integer, unique=True)
    branch_id: Mapped[int] = col(Integer)


class ResetTok(Base):
    __tablename__ = "reset_tokens"

    id: Mapped[int] = col(Integer, primary_key=True)
    user_id: Mapped[int] = col(Integer)
    h: Mapped[str] = col(unique=True)
    exp: Mapped[dt.datetime] = col(DateTime)


class UserMfa(Base):
    __tablename__ = "user_mfa"

    id: Mapped[int] = col(Integer, primary_key=True)
    user_id: Mapped[int] = col(Integer, unique=True)
    secret: Mapped[str] = col()
    enabled: Mapped[bool] = col(Boolean, default=False)


class EV(Base):
    __tablename__ = "email_verify"

    id: Mapped[int] = col(Integer, primary_key=True)
    user_id: Mapped[int] = col(Integer, unique=True)
    h: Mapped[str] = col()
    verified: Mapped[bool] = col(Boolean, default=False)


class MReport(Base):
    __tablename__ = "monthly_reports"
    __table_args__ = (UniqueConstraint("gym_id", "month"),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, index=True)
    month: Mapped[str] = col()
    pdf: Mapped[bytes] = col(LargeBinary)
    created: Mapped[dt.datetime] = col(DateTime, default=now)


class GymWA(Base):
    __tablename__ = "gym_whatsapp"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, unique=True)
    phone_number_id: Mapped[str] = col()
    token: Mapped[str] = col()
    template: Mapped[str] = col(default="gym_alert")
    display_phone: Mapped[str] = col(String, default="", server_default="")   # the number Meta says this account sends from
    verified_name: Mapped[str] = col(String, default="", server_default="")


class GymMail(Base):
    """Optional: the gym's own mailbox for the daily report (password encrypted)."""
    __tablename__ = "gym_mail"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, unique=True)
    host: Mapped[str] = col()
    port: Mapped[int] = col(Integer, default=587)
    username: Mapped[str] = col()
    password: Mapped[str] = col()
    from_addr: Mapped[str] = col()


class SupportTicket(Base):
    __tablename__ = "support_tickets"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    subject: Mapped[str] = col()
    description: Mapped[str] = col()
    status: Mapped[str] = col(default="OPEN", index=True)
    priority: Mapped[str] = col(default="NORMAL")
    created_at: Mapped[dt.datetime] = col(DateTime, default=now)
    updated_at: Mapped[dt.datetime] = col(DateTime, default=now, onupdate=now)


class SupportTicketMessage(Base):
    __tablename__ = "support_ticket_messages"

    id: Mapped[int] = col(Integer, primary_key=True)
    ticket_id: Mapped[int] = col(Integer, ForeignKey("support_tickets.id"), index=True)
    user_id: Mapped[int] = col(Integer, ForeignKey("users.id"))
    body: Mapped[str] = col()
    created_at: Mapped[dt.datetime] = col(DateTime, default=now)


class GymMemberTicket(Base):
    __tablename__ = "gym_member_tickets"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    member_id: Mapped[int] = col(Integer, ForeignKey("members.id"), index=True)
    subject: Mapped[str] = col()
    description: Mapped[str] = col()
    status: Mapped[str] = col(default="OPEN", index=True)
    created_at: Mapped[dt.datetime] = col(DateTime, default=now)
    updated_at: Mapped[dt.datetime] = col(DateTime, default=now, onupdate=now)


class GymMemberTicketMessage(Base):
    __tablename__ = "gym_member_ticket_messages"

    id: Mapped[int] = col(Integer, primary_key=True)
    ticket_id: Mapped[int] = col(Integer, ForeignKey("gym_member_tickets.id"), index=True)
    sender_role: Mapped[str] = col()
    member_id: Mapped[int | None] = col(Integer, ForeignKey("members.id"), nullable=True)
    user_id: Mapped[int | None] = col(Integer, ForeignKey("users.id"), nullable=True)
    body: Mapped[str] = col()
    created_at: Mapped[dt.datetime] = col(DateTime, default=now)


class DailyReport(Base):
    """One row per gym per day: makes the nightly owner report idempotent and auditable."""

    __tablename__ = "daily_reports"
    __table_args__ = (UniqueConstraint("gym_id", "report_date", name="uq_daily_reports_gym_day"),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    report_date: Mapped[dt.date] = col(Date)
    recipient: Mapped[str] = col(default="")
    channel: Mapped[str] = col(default="smtp")
    status: Mapped[str] = col(default="PENDING")
    attempts: Mapped[int] = col(Integer, default=0)
    error: Mapped[str] = col(default="")
    subject: Mapped[str] = col(default="")
    body_text: Mapped[str] = col(Text, default="")
    body_html: Mapped[str] = col(Text, default="")
    created: Mapped[dt.datetime] = col(DateTime, default=now)
    updated: Mapped[dt.datetime] = col(DateTime, default=now, onupdate=now)


class OwnerWaReport(Base):
    """One WhatsApp owner summary per gym per day (kept apart from the e-mail log)."""

    __tablename__ = "owner_wa_reports"
    __table_args__ = (UniqueConstraint("gym_id", "report_date", name="uq_owner_wa_reports_gym_day"),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    report_date: Mapped[dt.date] = col(Date)
    status: Mapped[str] = col(default="PENDING")
    attempts: Mapped[int] = col(Integer, default=0)
    error: Mapped[str] = col(default="")
    updated: Mapped[dt.datetime] = col(DateTime, default=now, onupdate=now)


class GymPhoto(Base):
    """One row per profile photo a gym owner uploads. The image itself lives in the owner's Google Drive."""
    __tablename__ = "gym_photos"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    uploaded_by: Mapped[str] = col(default="")
    file_name: Mapped[str] = col()
    drive_file_id: Mapped[str] = col(default="")
    drive_url: Mapped[str] = col(default="")
    mime: Mapped[str] = col(default="")
    size_bytes: Mapped[int] = col(Integer, default=0)
    is_current: Mapped[bool] = col(Boolean, default=False)
    uploaded_at: Mapped[dt.datetime] = col(DateTime, default=now)


class DriveConnection(Base):  # sheet_id/sheet_url: the live Google Sheet
    __tablename__ = "google_drive_connections"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), unique=True)
    email: Mapped[str] = col(default="")
    account_id: Mapped[str] = col(default="")
    access_token: Mapped[str] = col(Text, default="")  # Fernet encrypted
    refresh_token: Mapped[str] = col(Text, default="")  # Fernet encrypted
    token_expiry: Mapped[dt.datetime | None] = col(DateTime, nullable=True)
    root_folder_id: Mapped[str] = col(default="")
    sheet_id: Mapped[str] = col(default="", server_default="")
    sheet_url: Mapped[str] = col(default="", server_default="")
    status: Mapped[str] = col(default="NOT_CONNECTED")
    nonce: Mapped[str] = col(default="")
    enabled: Mapped[bool] = col(Boolean, default=False)
    timezone: Mapped[str] = col(default="Asia/Kolkata")
    report_time: Mapped[str] = col(default="23:59")
    connected_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)
    last_sync_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)


class DriveFolder(Base):
    __tablename__ = "google_drive_folders"
    __table_args__ = (UniqueConstraint("gym_id", "key", name="uq_drive_folder"),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    key: Mapped[str] = col()
    name: Mapped[str] = col()
    folder_id: Mapped[str] = col(default="")
    parent_id: Mapped[str] = col(default="")


class DriveSync(Base):
    __tablename__ = "google_drive_sync_logs"
    __table_args__ = (UniqueConstraint("gym_id", "day", name="uq_drive_sync_day"),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    day: Mapped[dt.date] = col(Date)
    status: Mapped[str] = col(default="NEW")
    file_id: Mapped[str] = col(default="")
    file_name: Mapped[str] = col(default="")
    url: Mapped[str] = col(default="")
    counts: Mapped[str] = col(Text, default="{}")
    error: Mapped[str] = col(default="")
    attempts: Mapped[int] = col(Integer, default=0)
    next_retry: Mapped[dt.datetime | None] = col(DateTime, nullable=True)
    started_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)
    completed_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)


class VoiceTemplate(Base):
    __tablename__ = "voice_message_templates"
    __table_args__ = (UniqueConstraint("gym_id", "purpose", "language", name="uq_voice_template"),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), index=True)
    purpose: Mapped[str] = col()
    language: Mapped[str] = col()
    text: Mapped[str] = col(Text)
    audio_url: Mapped[str] = col(default="")


class GymLogo(Base):
    __tablename__ = "gym_logos"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), unique=True)
    mime: Mapped[str] = col(default="image/png")
    data: Mapped[bytes] = col(LargeBinary)


class ExotelSettings(Base):
    """One gym's own Exotel account. Key and token are Fernet-encrypted."""

    __tablename__ = "gym_exotel_settings"

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"), unique=True)
    is_enabled: Mapped[bool] = col(Boolean, default=False)
    exotel_sid: Mapped[str] = col(String, unique=True)
    encrypted_api_key: Mapped[str] = col(Text)
    encrypted_api_token: Mapped[str] = col(Text)
    caller_id: Mapped[str] = col(default="")
    region: Mapped[str] = col(default="in")
    flow_configuration: Mapped[str] = col(Text, default="{}")
    default_language: Mapped[str] = col(default="hi")
    call_start_hour: Mapped[int] = col(Integer, default=10)
    call_end_hour: Mapped[int] = col(Integer, default=19)
    timezone: Mapped[str] = col(default="Asia/Kolkata")
    max_calls_per_member_per_day: Mapped[int] = col(Integer, default=1)
    max_retries: Mapped[int] = col(Integer, default=2)
    connection_status: Mapped[str] = col(default="NOT_CONFIGURED")
    status_detail: Mapped[str] = col(default="")
    last_tested_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)
    created_at: Mapped[dt.datetime] = col(DateTime, default=now)
    updated_at: Mapped[dt.datetime] = col(DateTime, default=now, onupdate=now)


class ExotelCallAttempt(Base):
    """One row per dial, including retries: call history, usage and daily limits."""

    __tablename__ = "exotel_call_attempts"
    __table_args__ = (Index("ix_exotel_attempts_gym_started", "gym_id", "started_at"),)

    id: Mapped[int] = col(Integer, primary_key=True)
    gym_id: Mapped[int] = col(Integer, ForeignKey("gyms.id"))
    job_id: Mapped[int] = col(Integer, ForeignKey("jobs.id"), index=True)
    member_id: Mapped[int] = col(Integer, ForeignKey("members.id"))
    sid: Mapped[str] = col(default="", index=True)
    status: Mapped[str] = col(default="submitting")
    language: Mapped[str] = col(default="")
    retry_number: Mapped[int] = col(Integer, default=0)
    duration: Mapped[int | None] = col(Integer, nullable=True)
    error: Mapped[str] = col(default="")
    started_at: Mapped[dt.datetime] = col(DateTime, default=now)
    completed_at: Mapped[dt.datetime | None] = col(DateTime, nullable=True)
