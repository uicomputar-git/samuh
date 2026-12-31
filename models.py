from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from datetime import datetime, date
from decimal import Decimal

db = SQLAlchemy()

class User(UserMixin, db.Model):
    id=db.Column(db.Integer, primary_key=True)
    full_name=db.Column(db.String(120), nullable=False)
    mobile=db.Column(db.String(10), unique=True, nullable=False, index=True)
    password_hash=db.Column(db.String(255), nullable=False)
    role=db.Column(db.String(10), default="customer", nullable=False)
    created_at=db.Column(db.DateTime, default=datetime.utcnow)

class ChitFundScheme(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    name=db.Column(db.String(100), nullable=False)
    code=db.Column(db.String(30), unique=True, nullable=False)
    monthly_installment=db.Column(db.Numeric(12,2), nullable=False)
    total_scheme_amount=db.Column(db.Numeric(14,2), nullable=False, default=Decimal("0"))
    total_members=db.Column(db.Integer, nullable=False)
    duration_months=db.Column(db.Integer, nullable=False)
    due_day=db.Column(db.Integer, default=5)
    fixed_penalty=db.Column(db.Numeric(12,2), default=Decimal("50"))
    daily_penalty=db.Column(db.Numeric(12,2), default=Decimal("0"))
    max_penalty=db.Column(db.Numeric(12,2), default=Decimal("500"))
    grace_days=db.Column(db.Integer, default=3)
    start_date=db.Column(db.Date, default=date.today)
    active=db.Column(db.Boolean, default=True)

class SchemeMember(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    user_id=db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    scheme_id=db.Column(db.Integer, db.ForeignKey("chit_fund_scheme.id"), nullable=False)
    status=db.Column(db.String(15), default="pending")
    joined_at=db.Column(db.DateTime, default=datetime.utcnow)
    user=db.relationship("User")
    scheme=db.relationship("ChitFundScheme")
    __table_args__=(db.UniqueConstraint("user_id","scheme_id",name="uq_member_scheme"),)

class Installment(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    member_id=db.Column(db.Integer, db.ForeignKey("scheme_member.id"), nullable=False)
    period=db.Column(db.String(7), nullable=False)
    amount=db.Column(db.Numeric(12,2), nullable=False)
    due_date=db.Column(db.Date, nullable=False)
    paid_at=db.Column(db.DateTime)
    payment_deadline=db.Column(db.DateTime)
    status=db.Column(db.String(15), default="pending")
    member=db.relationship("SchemeMember")
    __table_args__=(db.UniqueConstraint("member_id","period",name="uq_installment_period"),)

class AuctionRound(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    scheme_id=db.Column(db.Integer, db.ForeignKey("chit_fund_scheme.id"), nullable=False)
    period=db.Column(db.String(7), nullable=False)
    round_no=db.Column(db.Integer, nullable=False, default=1)
    status=db.Column(db.String(15), default="open")
    opened_at=db.Column(db.DateTime, default=datetime.utcnow)
    ends_at=db.Column(db.DateTime)
    closed_at=db.Column(db.DateTime)
    selected_bid_id=db.Column(db.Integer, db.ForeignKey("bid.id"))
    scheme=db.relationship("ChitFundScheme")
    selected_bid=db.relationship("Bid", foreign_keys=[selected_bid_id], post_update=True)
    __table_args__=(db.UniqueConstraint("scheme_id","period","round_no",name="uq_auction_scheme_period_round"),)

class Bid(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    auction_id=db.Column(db.Integer, db.ForeignKey("auction_round.id"), nullable=False)
    member_id=db.Column(db.Integer, db.ForeignKey("scheme_member.id"), nullable=False)
    amount=db.Column(db.Numeric(12,2), nullable=False)
    created_at=db.Column(db.DateTime, default=datetime.utcnow)
    updated_at=db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    status=db.Column(db.String(15), default="valid")
    member=db.relationship("SchemeMember")
    auction=db.relationship("AuctionRound", foreign_keys=[auction_id])
    __table_args__=(db.UniqueConstraint("auction_id","member_id",name="uq_bid_member_round"),)

class WinningBid(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    member_id=db.Column(db.Integer, db.ForeignKey("scheme_member.id"), nullable=False)
    scheme_id=db.Column(db.Integer, db.ForeignKey("chit_fund_scheme.id"), nullable=False)
    auction_id=db.Column(db.Integer, db.ForeignKey("auction_round.id"), nullable=False, unique=True)
    bid_id=db.Column(db.Integer, db.ForeignKey("bid.id"), nullable=False, unique=True)
    amount=db.Column(db.Numeric(12,2), nullable=False)
    approved=db.Column(db.Boolean, default=False)
    payout_amount=db.Column(db.Numeric(12,2), default=Decimal("0"))
    created_at=db.Column(db.DateTime, default=datetime.utcnow)
    member=db.relationship("SchemeMember")
    scheme=db.relationship("ChitFundScheme")
    auction=db.relationship("AuctionRound")
    __table_args__=(db.UniqueConstraint("member_id","scheme_id",name="uq_winner_member_scheme"),)

class DiscountDistribution(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    winning_id=db.Column(db.Integer, db.ForeignKey("winning_bid.id"), nullable=False)
    member_id=db.Column(db.Integer, db.ForeignKey("scheme_member.id"), nullable=False)
    amount=db.Column(db.Numeric(12,2), nullable=False)
    created_at=db.Column(db.DateTime, default=datetime.utcnow)
    member=db.relationship("SchemeMember")
    winning=db.relationship("WinningBid")
    __table_args__=(db.UniqueConstraint("winning_id","member_id",name="uq_discount_credit"),)


class DiscountSettlement(db.Model):
    """A discount credit applied against a specific member installment."""
    id=db.Column(db.Integer, primary_key=True)
    distribution_id=db.Column(db.Integer, db.ForeignKey("discount_distribution.id"), nullable=False)
    installment_id=db.Column(db.Integer, db.ForeignKey("installment.id"), nullable=False)
    amount=db.Column(db.Numeric(12,2), nullable=False)
    created_at=db.Column(db.DateTime, default=datetime.utcnow)
    distribution=db.relationship("DiscountDistribution")
    installment=db.relationship("Installment")
    __table_args__=(db.UniqueConstraint("distribution_id","installment_id",name="uq_discount_settlement"),)

class Payment(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    user_id=db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    installment_id=db.Column(db.Integer, db.ForeignKey("installment.id"))
    amount=db.Column(db.Numeric(12,2), nullable=False)
    gateway_order_id=db.Column(db.String(100), unique=True)
    gateway_payment_id=db.Column(db.String(100), unique=True)
    status=db.Column(db.String(15), default="created")
    mode=db.Column(db.String(15), default="simulated")
    created_at=db.Column(db.DateTime, default=datetime.utcnow)
    settled_at=db.Column(db.DateTime, default=datetime.utcnow)
    user=db.relationship("User")
    installment=db.relationship("Installment")

class Penalty(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    installment_id=db.Column(db.Integer, db.ForeignKey("installment.id"), unique=True, nullable=False)
    amount=db.Column(db.Numeric(12,2), nullable=False)
    reason=db.Column(db.String(200), default="Late installment")
    created_at=db.Column(db.DateTime, default=datetime.utcnow)

class Payout(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    winning_id=db.Column(db.Integer, db.ForeignKey("winning_bid.id"), unique=True, nullable=False)
    amount=db.Column(db.Numeric(12,2), nullable=False)
    status=db.Column(db.String(15), default="pending")
    reference=db.Column(db.String(100))
    processed_at=db.Column(db.DateTime)

class TransactionLedger(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    user_id=db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    member_id=db.Column(db.Integer, db.ForeignKey("scheme_member.id"))
    entry_type=db.Column(db.String(30), nullable=False)
    amount=db.Column(db.Numeric(12,2), nullable=False)
    description=db.Column(db.String(255))
    created_at=db.Column(db.DateTime, default=datetime.utcnow)

class AdminSettings(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    setting_key=db.Column(db.String(80), unique=True, nullable=False)
    setting_value=db.Column(db.String(255), nullable=False)

class AuditLog(db.Model):
    id=db.Column(db.Integer, primary_key=True)
    actor_id=db.Column(db.Integer, db.ForeignKey("user.id"))
    action=db.Column(db.String(100), nullable=False)
    details=db.Column(db.Text)
    created_at=db.Column(db.DateTime, default=datetime.utcnow)
