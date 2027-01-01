from flask import Flask, render_template, redirect, url_for, request, flash, abort, send_file, make_response
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from datetime import datetime, date, timedelta, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_CEILING, InvalidOperation
from io import BytesIO
from pathlib import Path
from werkzeug.utils import secure_filename
import sqlite3
import os
import csv
from config import Config, DATABASE_FILE
from models import *

app=Flask(__name__)
app.config.from_object(Config)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 MB database restore upload limit
BACKUP_DIR = DATABASE_FILE.parent.parent / "backups"
db.init_app(app)
login=LoginManager(app); login.login_view="login"
@login.user_loader
def load_user(uid): return db.session.get(User,int(uid))

def admin_required():
    if not current_user.is_authenticated or current_user.role!="admin": abort(403)
def money(v): return Decimal(str(v)).quantize(Decimal("0.01"))


def create_database_backup(prefix="manual"):
    """Create a consistent SQLite snapshot in the project's backups folder."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    if not DATABASE_FILE.exists():
        raise FileNotFoundError("The application database does not exist yet.")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    target = BACKUP_DIR / f"samuh_{prefix}_{stamp}.db"
    # SQLite's online backup API safely snapshots even if the app is in use.
    with sqlite3.connect(str(DATABASE_FILE), timeout=30) as source:
        with sqlite3.connect(str(target), timeout=30) as destination:
            source.backup(destination)
    return target


def get_database_backups():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    files = []
    for path in BACKUP_DIR.glob("*.db"):
        try:
            stat = path.stat()
            files.append({
                "name": path.name,
                "size": stat.st_size,
                "created": datetime.fromtimestamp(stat.st_mtime),
            })
        except OSError:
            continue
    return sorted(files, key=lambda item: item["created"], reverse=True)


def auction_month_number(scheme, period):
    """1-based scheme month for YYYY-MM, measured from the scheme start month."""
    year, month = map(int, period.split("-"))
    return (year - scheme.start_date.year) * 12 + (month - scheme.start_date.month) + 1


MINIMUM_BID_RATE = Decimal("0.01")


def auction_bid_limits(scheme, period):
    """Minimum bid = 1% of total scheme amount × remaining scheme months."""
    month_no = auction_month_number(scheme, period)
    remaining_months = scheme.duration_months - month_no + 1
    if month_no < 1 or remaining_months < 1:
        raise ValueError("Auction period is outside the scheme duration.")
    total_amount = money(
        scheme.total_scheme_amount
        if scheme.total_scheme_amount and scheme.total_scheme_amount > 0
        else scheme.monthly_installment * scheme.duration_months
    )
    minimum = money(total_amount * MINIMUM_BID_RATE * remaining_months)
    return minimum, None, month_no, remaining_months


def bid_color_class(amount, scheme, period):
    """Color a bid against the remaining auction value for that scheme month.

    Percentage = bid / (total scheme amount × remaining months) × 100.
    This keeps the bid color percentage aligned with the remaining-month minimum bid calculation.
    """
    month_no = auction_month_number(scheme, period)
    remaining_months = scheme.duration_months - month_no + 1
    if remaining_months < 1:
        return "bid-neutral"
    total_amount = money(
        scheme.total_scheme_amount
        if scheme.total_scheme_amount and scheme.total_scheme_amount > 0
        else scheme.monthly_installment * scheme.duration_months
    )
    comparison_base = total_amount * remaining_months
    if comparison_base <= 0:
        return "bid-neutral"
    percentage = money(amount) / comparison_base * Decimal("100")
    if Decimal("1") <= percentage <= Decimal("5"):
        return "bid-green"
    if Decimal("5") < percentage <= Decimal("10"):
        return "bid-yellow"
    if percentage > Decimal("10"):
        return "bid-red"
    return "bid-neutral"


def auction_end_iso(auction):
    return auction.ends_at.strftime("%Y-%m-%dT%H:%M:%S") if auction.ends_at else ""


def bid_color_style(amount, scheme, period):
    """Return explicit inline colors so bid bands remain visible even if CSS is cached."""
    css_class = bid_color_class(amount, scheme, period)
    styles = {
        "bid-green": "background-color:#d1e7dd;color:#0f5132;border:1px solid #0f5132;",
        "bid-yellow": "background-color:#fff3cd;color:#664d03;border:1px solid #664d03;",
        "bid-red": "background-color:#f8d7da;color:#842029;border:1px solid #842029;",
        "bid-neutral": "background-color:#e9ecef;color:#343a40;border:1px solid #6c757d;",
    }
    return styles.get(css_class, styles["bid-neutral"])


def discount_applied_to_installment(installment_id):
    value=db.session.query(func.coalesce(func.sum(DiscountSettlement.amount),0)).filter_by(installment_id=installment_id).scalar()
    return money(value or 0)

def settle_available_discount(member, installment):
    """Apply existing discount credits to this member's unpaid installments in FIFO order."""
    if installment.status=="paid":
        return
    already=discount_applied_to_installment(installment.id)
    remaining=max(Decimal("0.00"), money(installment.amount)-already)
    if remaining<=0:
        return
    # Discount is strictly month-specific: never carry a month's credit into another month.
    closed_month_auction=AuctionRound.query.filter_by(
        scheme_id=member.scheme_id, period=installment.period, status="closed"
    ).first()
    if not closed_month_auction:
        return
    credits=(DiscountDistribution.query.join(WinningBid, DiscountDistribution.winning_id==WinningBid.id)
             .join(AuctionRound, WinningBid.auction_id==AuctionRound.id)
             .filter(DiscountDistribution.member_id==member.id,
                     AuctionRound.scheme_id==member.scheme_id,
                     AuctionRound.period==installment.period,
                     AuctionRound.status=="closed")
             .order_by(DiscountDistribution.created_at,DiscountDistribution.id).all())
    for credit in credits:
        used=db.session.query(func.coalesce(func.sum(DiscountSettlement.amount),0)).filter_by(distribution_id=credit.id).scalar()
        available=max(Decimal("0.00"),money(credit.amount)-money(used or 0))
        if available<=0:
            continue
        applied=min(remaining,available)
        db.session.add(DiscountSettlement(distribution_id=credit.id,installment_id=installment.id,amount=applied))
        db.session.flush()
        remaining=money(remaining-applied)
        if remaining<=0:
            break
    # A discount that covers the full installment settles it without a cash payment.
    applied_total=discount_applied_to_installment(installment.id)
    if applied_total>=money(installment.amount) and installment.status!="paid":
        installment.status="paid"
        installment.paid_at=datetime.utcnow()
        if not Payment.query.filter_by(installment_id=installment.id,status="paid").first():
            db.session.add(Payment(user_id=member.user_id,installment_id=installment.id,
                                   amount=Decimal("0.00"),status="paid",mode="discount_settlement"))
        db.session.add(TransactionLedger(user_id=member.user_id,member_id=member.id,
            entry_type="installment_discount_settlement",amount=money(installment.amount),
            description=f"Installment {installment.period} fully settled using discount credit"))



def distribute_winning_discount(w):
    """Share the winning bid equally among every member, including the winner,
    and apply it only to the installment for the auction month."""
    if w.approved:
        return
    w.approved=True
    members=SchemeMember.query.filter_by(
        scheme_id=w.scheme_id,status="approved"
    ).order_by(SchemeMember.id).all()
    if not members:
        return
    cents=int(money(w.amount)*100)
    base,remainder=divmod(cents,len(members))
    for idx,member in enumerate(members):
        share=Decimal(base+(1 if idx<remainder else 0))/100
        credit=DiscountDistribution(winning_id=w.id,member_id=member.id,amount=share)
        db.session.add(credit)
        db.session.add(TransactionLedger(
            user_id=member.user_id,member_id=member.id,
            entry_type="discount_credit",amount=share,
            description=f"Equal monthly auction discount from {w.scheme.name} ({w.auction.period})"
        ))
        db.session.flush()
        installment=Installment.query.filter_by(
            member_id=member.id,period=w.auction.period
        ).first()
        if installment and installment.status!="paid":
            settle_available_discount(member,installment)


def refresh_installment_windows(items=None):
    """Payment window starts when the latest same-month auction closes; ends 48 hours later."""
    if items is None:
        items=Installment.query.filter(Installment.status!="paid").all()
    now=datetime.utcnow()
    for inst in items:
        if inst.status=="paid":
            continue
        settle_available_discount(inst.member,inst)
        latest=AuctionRound.query.filter_by(scheme_id=inst.member.scheme_id,period=inst.period).order_by(AuctionRound.round_no.desc()).first()
        if latest and latest.status=="closed" and latest.closed_at:
            inst.payment_deadline=latest.closed_at+timedelta(days=2)
            inst.status="overdue" if now>inst.payment_deadline else "pending"
        else:
            inst.payment_deadline=None
            inst.status="pending"
    db.session.flush()

@app.context_processor
def inject():
    return {"today":date.today(), "now_local":datetime.now().strftime("%Y-%m-%dT%H:%M"),
            "discount_applied_for":discount_applied_to_installment,
            "auction_bid_limits":auction_bid_limits,
            "bid_color_class":bid_color_class,
            "bid_color_style":bid_color_style,
            "auction_end_iso":auction_end_iso}

@app.route("/")
def home():
    return redirect(url_for("dashboard")) if current_user.is_authenticated else redirect(url_for("login"))

@app.route("/register",methods=["GET","POST"])
def register():
    if request.method=="POST":
        name=request.form.get("full_name","").strip(); mobile=request.form.get("mobile","").strip()
        pw=request.form.get("password",""); confirm=request.form.get("confirm_password","")
        if not name or len(mobile)!=10 or not mobile.isdigit() or len(pw)<8 or pw!=confirm:
            flash("Enter a name, valid 10-digit mobile and matching password (minimum 8 characters).","danger")
        elif User.query.filter_by(mobile=mobile).first(): flash("Mobile number already registered.","danger")
        else:
            u=User(full_name=name,mobile=mobile,password_hash=generate_password_hash(pw))
            db.session.add(u); db.session.commit(); flash("Registration successful. Please log in.","success"); return redirect(url_for("login"))
    return render_template("register.html")
@app.route("/login",methods=["GET","POST"])
def login():
    if request.method=="POST":
        u=User.query.filter_by(mobile=request.form.get("mobile","").strip()).first()
        if u and check_password_hash(u.password_hash,request.form.get("password","")):
            login_user(u); return redirect(url_for("dashboard"))
        flash("Invalid mobile number or password.","danger")
    return render_template("login.html")
@app.route("/logout")
@login_required
def logout(): logout_user(); return redirect(url_for("login"))
@app.route("/change-password",methods=["GET","POST"])
@login_required
def change_password():
    if request.method=="POST":
        if not check_password_hash(current_user.password_hash,request.form.get("old_password","")): flash("Current password is incorrect.","danger")
        elif len(request.form.get("password",""))<8 or request.form.get("password")!=request.form.get("confirm_password"): flash("New passwords must match and be at least 8 characters.","danger")
        else:
            current_user.password_hash=generate_password_hash(request.form["password"]); db.session.commit(); flash("Password changed.","success"); return redirect(url_for("dashboard"))
    return render_template("change_password.html")

@app.route("/dashboard")
@login_required
def dashboard():
    if current_user.role=="admin":
        refresh_installment_windows()
        db.session.commit()
        return render_template("admin_dashboard.html",customers=User.query.filter_by(role="customer").count(),
          schemes=ChitFundScheme.query.filter_by(active=True).count(),members=SchemeMember.query.filter_by(status="approved").count(),
          collections=db.session.query(func.coalesce(func.sum(Payment.amount),0)).filter_by(status="paid").scalar(),
          pending=Installment.query.filter_by(status="pending").count(),overdue=Installment.query.filter_by(status="overdue").count(),auctions=AuctionRound.query.count(),
          winners=WinningBid.query.count(),discounts=db.session.query(func.coalesce(func.sum(DiscountDistribution.amount),0)).scalar(),
          all_schemes=ChitFundScheme.query.filter_by(active=True).all())
    memberships=SchemeMember.query.filter_by(user_id=current_user.id).all()
    refresh_installment_windows()
    db.session.commit()
    member_ids=[m.id for m in memberships]
    installments=Installment.query.filter(Installment.member_id.in_(member_ids)).all() if member_ids else []
    paid=sum((i.amount for i in installments if i.status=="paid"),Decimal("0"))
    overdue_count=sum(1 for i in installments if i.status=="overdue")
    discount=db.session.query(func.coalesce(func.sum(DiscountDistribution.amount),0)).filter(DiscountDistribution.member_id.in_(member_ids)).scalar() if member_ids else 0
    discount_rows=DiscountDistribution.query.filter(DiscountDistribution.member_id.in_(member_ids)).order_by(DiscountDistribution.created_at.desc()).all() if member_ids else []
    winning_bids=WinningBid.query.filter(WinningBid.member_id.in_(member_ids)).order_by(WinningBid.created_at.desc()).all() if member_ids else []
    winning_ids=[w.id for w in winning_bids]
    winning_payouts=Payout.query.filter(Payout.winning_id.in_(winning_ids)).all() if winning_ids else []
    return render_template("customer_dashboard.html",memberships=memberships,paid=paid,installments=installments,items=installments,discount=discount,discount_rows=discount_rows,overdue_count=overdue_count,winning_bids=winning_bids,winning_payouts=winning_payouts)

@app.route("/schemes")
@login_required
def schemes():
    available_schemes = ChitFundScheme.query.filter_by(active=True).all()
    scheme_availability = {}
    for scheme in available_schemes:
        approved_count = SchemeMember.query.filter_by(scheme_id=scheme.id, status="approved").count()
        available_seats = max(0, scheme.total_members - approved_count)
        scheme_availability[scheme.id] = {
            "approved_count": approved_count,
            "available_seats": available_seats,
            "is_full": available_seats == 0,
        }
    return render_template("schemes.html", schemes=available_schemes, scheme_availability=scheme_availability)
@app.route("/join/<int:sid>",methods=["POST"])
@login_required
def join_scheme(sid):
    s=db.session.get(ChitFundScheme,sid) or abort(404)
    if SchemeMember.query.filter_by(user_id=current_user.id,scheme_id=sid).first(): flash("You have already requested/joined this scheme.","warning")
    elif SchemeMember.query.filter_by(scheme_id=sid,status="approved").count()>=s.total_members: flash("Scheme is full.","danger")
    else:
        db.session.add(SchemeMember(user_id=current_user.id,scheme_id=sid)); db.session.commit(); flash("Membership request submitted for admin approval.","success")
    return redirect(url_for("schemes"))

@app.route("/installments")
@login_required
def installments():
    refresh_installment_windows()
    db.session.commit()
    selected_scheme_id = request.args.get("scheme_id", type=int)
    if current_user.role == "admin":
        schemes = ChitFundScheme.query.order_by(ChitFundScheme.name).all()
        q = Installment.query.join(SchemeMember)
    else:
        memberships = SchemeMember.query.filter_by(user_id=current_user.id, status="approved").all()
        allowed_scheme_ids = [m.scheme_id for m in memberships]
        schemes = ChitFundScheme.query.filter(ChitFundScheme.id.in_(allowed_scheme_ids)).order_by(ChitFundScheme.name).all() if allowed_scheme_ids else []
        q = Installment.query.join(SchemeMember).filter(
            SchemeMember.user_id == current_user.id,
            SchemeMember.status == "approved"
        )
    if selected_scheme_id:
        allowed_ids = {s.id for s in schemes}
        if selected_scheme_id not in allowed_ids:
            abort(403)
        q = q.filter(SchemeMember.scheme_id == selected_scheme_id)
    items = q.order_by(Installment.due_date.desc(), Installment.id.desc()).all()
    return render_template("installments.html", items=items, schemes=schemes, selected_scheme_id=selected_scheme_id)
@app.route("/admin/members")
@login_required
def admin_members():
    admin_required(); return render_template("members.html",members=SchemeMember.query.order_by(SchemeMember.joined_at.desc()).all())
@app.route("/admin/member/<int:mid>/<action>",methods=["POST"])
@login_required
def member_action(mid,action):
    admin_required(); m=db.session.get(SchemeMember,mid) or abort(404)
    if action=="approve":
        if m.status != "approved" and SchemeMember.query.filter_by(scheme_id=m.scheme_id,status="approved").count()>=m.scheme.total_members:
            flash("Scheme capacity reached.","danger")
        else:
            was_approved = m.status == "approved"
            m.status="approved"
            # Create the current-period installment once when membership becomes approved.
            if not was_approved:
                period=date.today().strftime("%Y-%m")
                due=date(date.today().year,date.today().month,min(m.scheme.due_day,28))
                if not Installment.query.filter_by(member_id=m.id,period=period).first():
                    new_inst=Installment(member_id=m.id,period=period,amount=m.scheme.monthly_installment,due_date=due)
                    db.session.add(new_inst); db.session.flush(); settle_available_discount(m,new_inst)
            db.session.commit(); flash("Membership status updated to Approved.","success")
    elif action=="reject":
        m.status="rejected"; db.session.commit(); flash("Membership status updated to Rejected.","success")
    elif action=="pending":
        m.status="pending"; db.session.commit(); flash("Membership status updated to Pending.","success")
    else:
        abort(400)
    return redirect(url_for("admin_members"))

@app.route("/admin/customer/<int:uid>/reset-password",methods=["POST"])
@login_required
def admin_reset_customer_password(uid):
    admin_required()
    customer=db.session.get(User,uid) or abort(404)
    if customer.role != "customer":
        abort(400)
    password=request.form.get("new_password","")
    confirm=request.form.get("confirm_password","")
    if len(password)<8 or password!=confirm:
        flash("New password and confirmation must match and contain at least 8 characters.","danger")
    else:
        customer.password_hash=generate_password_hash(password)
        db.session.commit()
        flash(f"Password reset successfully for {customer.full_name}. Share the new password securely.","success")
    return redirect(url_for("admin_members"))

@app.route("/admin/schemes",methods=["GET","POST"])
@login_required
def admin_schemes():
    admin_required()
    if request.method=="POST":
        try:
            total_members=int(request.form["total_members"])
            duration_months=int(request.form["duration_months"])
            if total_members != duration_months:
                raise ValueError("For this chit model, total members must equal scheme duration in months.")
            total_scheme_amount=money(request.form["total_scheme_amount"])
            if total_scheme_amount <= 0 or duration_months <= 0:
                raise ValueError("Total scheme amount and duration must be greater than zero.")
            monthly_installment=money(total_scheme_amount / Decimal(duration_months))
            s=ChitFundScheme(name=request.form["name"],code=request.form["code"],
             monthly_installment=monthly_installment,total_scheme_amount=total_scheme_amount,
             total_members=total_members,duration_months=duration_months,
             due_day=int(request.form.get("due_day","5")),
             fixed_penalty=money(request.form.get("fixed_penalty","50")),
             grace_days=int(request.form.get("grace_days","3")),
             start_date=date.fromisoformat(request.form["start_date"]))
            db.session.add(s)
            db.session.flush()
            # The administrator occupies one of the scheme's total shares.
            admin_share = SchemeMember(user_id=current_user.id, scheme_id=s.id, status="approved")
            db.session.add(admin_share)
            db.session.commit()
            flash("Scheme created. One share has been reserved for the administrator and is included in total scheme capacity.","success")
        except Exception as e: db.session.rollback(); flash("Unable to create scheme: "+str(e),"danger")
    return render_template("admin_schemes.html",schemes=ChitFundScheme.query.all())
@app.route("/admin/scheme/<int:sid>/update",methods=["POST"])
@login_required
def update_scheme(sid):
    admin_required()
    s=db.session.get(ChitFundScheme,sid) or abort(404)
    try:
        name=request.form["name"].strip()
        code=request.form["code"].strip()
        total_members=int(request.form["total_members"])
        duration_months=int(request.form["duration_months"])
        total_scheme_amount=money(request.form["total_scheme_amount"])
        due_day=int(request.form.get("due_day", "5"))
        fixed_penalty=money(request.form.get("fixed_penalty", "50"))
        grace_days=int(request.form.get("grace_days", "3"))
        start_date=date.fromisoformat(request.form["start_date"])
        if not name or not code:
            raise ValueError("Scheme name and code are required.")
        if total_members != duration_months:
            raise ValueError("Total members must equal scheme duration in months.")
        if total_members < 1 or duration_months < 1 or total_scheme_amount <= 0:
            raise ValueError("Amount, members and duration must be greater than zero.")
        if not 1 <= due_day <= 28 or fixed_penalty < 0 or grace_days < 0:
            raise ValueError("Please enter valid due day, penalty and grace days.")
        duplicate=ChitFundScheme.query.filter(ChitFundScheme.code==code, ChitFundScheme.id!=s.id).first()
        if duplicate:
            raise ValueError("That scheme code is already in use.")
        s.name=name; s.code=code; s.total_members=total_members
        s.duration_months=duration_months; s.total_scheme_amount=total_scheme_amount
        s.monthly_installment=money(total_scheme_amount / Decimal(duration_months))
        s.due_day=due_day; s.fixed_penalty=fixed_penalty; s.grace_days=grace_days
        s.start_date=start_date
        admin_share = SchemeMember.query.filter_by(scheme_id=s.id, user_id=current_user.id).first()
        if not admin_share:
            approved_now = SchemeMember.query.filter_by(scheme_id=s.id, status="approved").count()
            if approved_now >= total_members:
                raise ValueError("Reserve one place within total member capacity for the administrator share before saving this scheme.")
            db.session.add(SchemeMember(user_id=current_user.id, scheme_id=s.id, status="approved"))
        elif admin_share.status != "approved":
            admin_share.status = "approved"
        approved_after = SchemeMember.query.filter_by(scheme_id=s.id, status="approved").count()
        if approved_after > total_members:
            raise ValueError("Total member capacity must include the administrator's one share and all approved customer shares.")
        db.session.commit()
        flash("Scheme updated successfully. Please review existing installments and auction records if financial terms changed.", "success")
    except Exception as e:
        db.session.rollback()
        flash("Unable to update scheme: " + str(e), "danger")
    return redirect(url_for("admin_schemes"))

@app.route("/admin/scheme/<int:sid>/toggle",methods=["POST"])
@login_required
def toggle_scheme(sid):
    admin_required(); s=db.session.get(ChitFundScheme,sid) or abort(404); s.active=not s.active; db.session.commit(); return redirect(url_for("admin_schemes"))

@app.route("/admin/generate-installments",methods=["POST"])
@login_required
def generate_installments():
    admin_required(); period=request.form.get("period") or date.today().strftime("%Y-%m")
    y,m=map(int,period.split("-"))
    for member in SchemeMember.query.filter_by(status="approved").all():
        due=date(y,m,min(member.scheme.due_day,28))
        if not Installment.query.filter_by(member_id=member.id,period=period).first():
            new_inst=Installment(member_id=member.id,period=period,amount=member.scheme.monthly_installment,due_date=due)
            db.session.add(new_inst); db.session.flush(); settle_available_discount(member,new_inst)
    db.session.commit(); flash("Missing installments generated for "+period+".","success"); return redirect(url_for("installments"))

def add_penalty(inst):
    if inst.status=="paid" or Penalty.query.filter_by(installment_id=inst.id).first():
        return Decimal("0.00")
    scheme=inst.member.scheme
    reference_date=inst.payment_deadline.date() if inst.payment_deadline else inst.due_date
    late_days=(date.today()-reference_date).days-scheme.grace_days
    if late_days<=0:
        return Decimal("0.00")
    amount=min(money(scheme.fixed_penalty+scheme.daily_penalty*late_days),money(scheme.max_penalty))
    db.session.add(Penalty(installment_id=inst.id,amount=amount))
    db.session.add(TransactionLedger(user_id=inst.member.user_id,member_id=inst.member_id,entry_type="penalty",amount=amount,description=f"Late penalty for {inst.period}"))
    return amount

@app.route("/pay/<int:iid>",methods=["POST"])
@login_required
def pay(iid):
    inst=db.session.get(Installment,iid) or abort(404)
    if current_user.role!="admin" and inst.member.user_id!=current_user.id:
        abort(403)
    if inst.status=="paid":
        flash("Installment already paid.","warning")
        return redirect(url_for("installments"))
    refresh_installment_windows([inst])
    latest=AuctionRound.query.filter_by(scheme_id=inst.member.scheme_id,period=inst.period).order_by(AuctionRound.round_no.desc()).first()
    if not latest or latest.status!="closed" or not latest.closed_at:
        db.session.rollback()
        flash("Installment payment opens only after the monthly auction is closed.","warning")
        return redirect(url_for("installments"))
    if datetime.utcnow()>latest.closed_at+timedelta(days=2):
        inst.status="overdue"
    discount_used=discount_applied_to_installment(inst.id)
    cash_installment=max(Decimal("0.00"),money(inst.amount)-discount_used)
    penalty=add_penalty(inst)
    total=money(cash_installment+penalty)
    payment_mode="discount_settlement" if total==0 else "simulated"
    p=Payment(user_id=inst.member.user_id,installment_id=inst.id,amount=total,status="paid",mode=payment_mode)
    db.session.add(p)
    inst.status="paid"
    inst.paid_at=datetime.utcnow()
    if cash_installment>0:
        db.session.add(TransactionLedger(user_id=inst.member.user_id,member_id=inst.member_id,entry_type="installment_payment",amount=cash_installment,description=f"Cash payment for {inst.period}; discount applied ₹{discount_used}"))
    else:
        db.session.add(TransactionLedger(user_id=inst.member.user_id,member_id=inst.member_id,entry_type="installment_discount_settlement",amount=discount_used,description=f"Installment {inst.period} fully settled using discount credit"))
    db.session.commit()
    flash(f"Simulated payment recorded. Discount applied ₹{discount_used}; amount paid ₹{total}. This transaction does not transfer real money.","success")
    return redirect(url_for("installments"))

@app.route("/admin/installment/<int:iid>/settlement",methods=["POST"])
@login_required
def update_installment_settlement(iid):
    admin_required()
    inst=db.session.get(Installment,iid) or abort(404)
    status=request.form.get("status", "pending").strip().lower()
    if status not in {"pending", "paid", "overdue"}:
        abort(400)
    raw_date=request.form.get("settled_at", "").strip()
    try:
        settled_at=datetime.strptime(raw_date, "%Y-%m-%dT%H:%M") if raw_date else None
    except ValueError:
        flash("Invalid installment settlement date/time.", "danger")
        return redirect(url_for("installments"))
    if status=="paid" and settled_at is None:
        settled_at=datetime.utcnow()
    inst.status=status
    inst.paid_at=settled_at if status=="paid" else None
    payments=Payment.query.filter_by(installment_id=inst.id).order_by(Payment.id.desc()).all()
    for payment in payments:
        payment.status="paid" if status=="paid" else "cancelled"
        payment.settled_at=settled_at if status=="paid" else None
    db.session.add(AuditLog(actor_id=current_user.id,action="installment_settlement_updated",details=f"Installment {inst.id}: status={status}, settled_at={settled_at}"))
    db.session.commit()
    flash("Installment settlement status and date updated.", "success")
    return redirect(url_for("installments"))

@app.route("/auctions")
@login_required
def auctions():
    if current_user.role=="admin":
        rounds=AuctionRound.query.order_by(AuctionRound.period.desc(),AuctionRound.scheme_id, AuctionRound.round_no.desc()).all()
        leader_map={a.id: (db.session.get(Bid,a.selected_bid_id) if a.status=="closed" and a.selected_bid_id else Bid.query.filter_by(auction_id=a.id,status="valid").order_by(Bid.amount.desc(),Bid.created_at.asc(),Bid.id.asc()).first()) for a in rounds}
        return render_template("auctions.html",rounds=rounds,schemes=ChitFundScheme.query.filter_by(active=True).all(),bid_map={},leader_map=leader_map,winning_scheme_ids=set(),approved_auction_ids={w.auction_id for w in WinningBid.query.all()})
    memberships=SchemeMember.query.filter_by(user_id=current_user.id,status="approved").all()
    scheme_ids=[m.scheme_id for m in memberships]
    rounds=AuctionRound.query.filter(AuctionRound.scheme_id.in_(scheme_ids)).order_by(AuctionRound.period.desc(),AuctionRound.round_no.desc()).all() if scheme_ids else []
    member_map={m.scheme_id:m for m in memberships}
    bid_map={a.id:Bid.query.filter_by(auction_id=a.id,member_id=member_map[a.scheme_id].id).first() for a in rounds}
    winning_scheme_ids={w.scheme_id for w in WinningBid.query.filter(WinningBid.member_id.in_([m.id for m in memberships])).all()} if memberships else set()
    leader_map={a.id: (db.session.get(Bid,a.selected_bid_id) if a.status=="closed" and a.selected_bid_id else Bid.query.filter_by(auction_id=a.id,status="valid").order_by(Bid.amount.desc(),Bid.created_at.asc(),Bid.id.asc()).first()) for a in rounds}
    return render_template("auctions.html",rounds=rounds,schemes=[],bid_map=bid_map,leader_map=leader_map,winning_scheme_ids=winning_scheme_ids,approved_auction_ids=set())

@app.route("/admin/auction/open",methods=["POST"])
@login_required
def open_auction():
    admin_required()
    sid=int(request.form["scheme_id"]); period=request.form["period"]
    scheme=db.session.get(ChitFundScheme,sid) or abort(404)
    try:
        year,month=map(int,period.split("-"))
        month_no=(year-scheme.start_date.year)*12+(month-scheme.start_date.month)+1
    except (ValueError, AttributeError):
        flash("Invalid auction month or scheme start date.","danger")
        return redirect(url_for("auctions"))
    approved=SchemeMember.query.filter_by(scheme_id=sid,status="approved").all()
    if not scheme.active:
        flash("Cannot open an auction for an inactive scheme.","danger")
    elif len(approved)!=scheme.total_members:
        flash(f"Cannot start auction: {scheme.name} requires exactly {scheme.total_members} approved members; currently {len(approved)} are approved.","danger")
    elif AuctionRound.query.filter_by(scheme_id=sid,period=period).first():
        flash(f"An auction already exists for {scheme.name} in {period}. Only one auction is allowed per scheme per month.","warning")
    elif month_no == 2:
        # Month 2 is reserved for the administrator's included share. No customer
        # bidding takes place; the full monthly pool is allocated to the admin.
        admin_share = SchemeMember.query.filter_by(
            scheme_id=sid, user_id=current_user.id, status="approved"
        ).first()
        if not admin_share:
            flash("This scheme does not have an approved administrator share. For existing schemes, reserve one place within total capacity for the admin before proceeding.","danger")
        elif WinningBid.query.filter_by(member_id=admin_share.id, scheme_id=sid).first():
            flash("The administrator share has already received its scheme payout.","warning")
        else:
            try:
                due=date(year,month,min(scheme.due_day,28))
                for approved_member in approved:
                    if not Installment.query.filter_by(member_id=approved_member.id,period=period).first():
                        db.session.add(Installment(member_id=approved_member.id,period=period,amount=scheme.monthly_installment,due_date=due))
                auction=AuctionRound(scheme_id=sid,period=period,round_no=1,status="closed",opened_at=datetime.utcnow(),closed_at=datetime.utcnow())
                db.session.add(auction)
                db.session.flush()
                admin_bid=Bid(auction_id=auction.id,member_id=admin_share.id,amount=Decimal("0.00"),status="selected")
                db.session.add(admin_bid)
                db.session.flush()
                auction.selected_bid_id=admin_bid.id
                gross=money(scheme.monthly_installment*scheme.total_members)
                winner=WinningBid(member_id=admin_share.id,scheme_id=sid,auction_id=auction.id,bid_id=admin_bid.id,amount=Decimal("0.00"),payout_amount=gross,approved=True)
                db.session.add(winner)
                db.session.flush()
                db.session.add(Payout(
                    winning_id=winner.id, amount=gross, status="paid",
                    reference="Internal administrator share ledger credit",
                    processed_at=datetime.utcnow()
                ))
                db.session.add(TransactionLedger(
                    user_id=current_user.id, member_id=admin_share.id,
                    entry_type="admin_share_payout", amount=gross,
                    description=f"Month 2 administrator share payout allocation for {scheme.name} ({period})"
                ))
                db.session.commit()
                flash(f"Month 2: bidding was skipped. Full scheme pool ₹{gross} has been credited to the administrator's internal Samuh ledger for the admin share. Record external payment separately if money is transferred.","success")
            except Exception as e:
                db.session.rollback()
                flash(f"Administrator share settlement failed: {e}","danger")
    elif month_no == scheme.duration_months:
        # Final month has no auction: the only member who has not won receives
        # the full monthly pool as their payout.
        previous_winners={w.member_id for w in WinningBid.query.filter_by(scheme_id=sid).all()}
        remaining_members=[m for m in approved if m.id not in previous_winners]
        if len(remaining_members)!=1:
            flash(f"Final-month settlement requires exactly one member who has not won yet; found {len(remaining_members)}. Review prior winning records before proceeding.","danger")
        else:
            try:
                member=remaining_members[0]
                due=date(year,month,min(scheme.due_day,28))
                for approved_member in approved:
                    if not Installment.query.filter_by(member_id=approved_member.id,period=period).first():
                        db.session.add(Installment(member_id=approved_member.id,period=period,amount=scheme.monthly_installment,due_date=due))
                auction=AuctionRound(scheme_id=sid,period=period,round_no=1,status="closed",opened_at=datetime.utcnow(),closed_at=datetime.utcnow())
                db.session.add(auction)
                db.session.flush()
                final_bid=Bid(auction_id=auction.id,member_id=member.id,amount=Decimal("0.00"),status="selected")
                db.session.add(final_bid)
                db.session.flush()
                auction.selected_bid_id=final_bid.id
                gross=money(scheme.monthly_installment*scheme.total_members)
                winner=WinningBid(member_id=member.id,scheme_id=sid,auction_id=auction.id,bid_id=final_bid.id,amount=Decimal("0.00"),payout_amount=gross,approved=True)
                db.session.add(winner)
                db.session.flush()
                db.session.add(Payout(winning_id=winner.id,amount=gross))
                db.session.commit()
                flash(f"Final month: no bidding required. {member.user.full_name} is the last remaining member and has been assigned the full payout of ₹{gross}.","success")
            except Exception as e:
                db.session.rollback()
                flash(f"Final-month settlement failed: {e}","danger")
    else:
        try:
            ends_at=datetime.fromisoformat(request.form["ends_at"])
            if ends_at <= datetime.now():
                raise ValueError("Bidding end date and time must be in the future.")
            minimum,maximum,month_no,remaining=auction_bid_limits(scheme,period)
            year,month=map(int,period.split("-"))
            due=date(year,month,min(scheme.due_day,28))
            for member in approved:
                if not Installment.query.filter_by(member_id=member.id,period=period).first():
                    db.session.add(Installment(member_id=member.id,period=period,
                        amount=scheme.monthly_installment,due_date=due))
            db.session.add(AuctionRound(scheme_id=sid,period=period,round_no=1,status="open",ends_at=ends_at))
            db.session.commit()
            flash(f"Auction opened for month {month_no}/{scheme.duration_months}. Minimum bid ₹{minimum}; there is no maximum bid. Highest bid is divided equally among all {scheme.total_members} members.","success")
        except Exception as e:
            db.session.rollback()
            flash(str(e),"danger")
    return redirect(url_for("auctions"))

@app.route("/admin/auction/<int:aid>/reopen",methods=["POST"])
@login_required
def reopen_auction(aid):
    admin_required()
    a=db.session.get(AuctionRound,aid) or abort(404)
    if a.status!="closed":
        flash("Only a closed auction can be reopened.","warning")
    elif WinningBid.query.filter_by(auction_id=aid).first():
        flash("This auction has an approved winner record and cannot be reopened. Create a new round if legally and operationally permitted.","danger")
    else:
        a.status="open"
        a.closed_at=None
        a.selected_bid_id=None
        for bid in Bid.query.filter_by(auction_id=aid).all():
            bid.status="valid"
        installments=Installment.query.join(SchemeMember).filter(
            SchemeMember.scheme_id==a.scheme_id,Installment.period==a.period,Installment.status!="paid"
        ).all()
        for inst in installments:
            inst.payment_deadline=None
            inst.status="pending"
        db.session.commit()
        flash(f"Same auction round {a.round_no} reopened. Existing bids are retained and can be updated until it closes again.","success")
    return redirect(url_for("auctions"))

@app.route("/bid/<int:aid>",methods=["POST"])
@login_required
def place_bid(aid):
    a=db.session.get(AuctionRound,aid) or abort(404)
    if current_user.role!="customer": abort(403)
    m=SchemeMember.query.filter_by(user_id=current_user.id,scheme_id=a.scheme_id,status="approved").first()
    if not m: abort(403)
    if WinningBid.query.filter_by(member_id=m.id,scheme_id=a.scheme_id).first():
        flash("You have already won a bid in this scheme. You are not eligible for future bidding in this scheme.","danger")
    elif Bid.query.join(AuctionRound, Bid.auction_id==AuctionRound.id).filter(
            AuctionRound.scheme_id==a.scheme_id, AuctionRound.period==a.period,
            Bid.member_id==m.id, Bid.auction_id!=aid).first():
        flash("Only one bid per member is allowed in this scheme for this month.","danger")
    elif a.status!="open":
        flash("Auction is closed. You cannot change your bid.","danger")
    elif a.ends_at and datetime.now() >= a.ends_at:
        flash("Bidding deadline has passed. You can no longer submit or update a bid; ask Admin to close the auction.","danger")
    elif AuctionRound.query.filter(AuctionRound.scheme_id==a.scheme_id,AuctionRound.status=="closed",AuctionRound.selected_bid_id==Bid.id).join(Bid, AuctionRound.selected_bid_id==Bid.id).filter(Bid.member_id==m.id).first():
        flash("Your bid has already been selected in another closed auction. Wait for admin approval or reopening.","danger")
    else:
        try:
            submitted_amount=Decimal(str(request.form["amount"]).strip())
            if submitted_amount != submitted_amount.to_integral_value():
                raise ValueError("Bid must be a whole rupee amount. Paise/decimal bids are not allowed.")
            amount=money(submitted_amount)
            minimum,maximum,month_no,remaining=auction_bid_limits(a.scheme,a.period)
            # Bids must be whole rupees; round a fractional calculated minimum upward.
            minimum=minimum.to_integral_value(rounding=ROUND_CEILING)
            existing=Bid.query.filter_by(auction_id=aid,member_id=m.id).first()
            highest_other_bid=Bid.query.filter(
                Bid.auction_id==aid, Bid.status=="valid", Bid.member_id!=m.id
            ).order_by(Bid.amount.desc(),Bid.created_at.asc(),Bid.id.asc()).first()
            # A bidder may correct their own mistaken bid upward OR downward.
            # The corrected amount only needs to satisfy the scheme minimum and
            # remain at least ₹1 above the highest competing member's bid.
            required_amount=minimum
            if highest_other_bid:
                required_amount=max(required_amount, money(highest_other_bid.amount + Decimal("1")))
            if amount<required_amount:
                flash(f"Bid must be at least ₹{required_amount:.0f}. It must meet the scheme minimum and stay at least ₹1 above the highest competing bid. You may decrease your own previous bid if it remains above this amount. Whole rupee bids only; paise are not allowed.","danger")
            else:
                if existing:
                    existing.amount=amount
                    existing.updated_at=datetime.utcnow()
                    existing.status="valid"
                    message="Your bid has been updated successfully. You may update it again any number of times while the auction remains open and before its deadline."
                else:
                    db.session.add(Bid(auction_id=aid,member_id=m.id,amount=amount,status="valid"))
                    message="Your bid has been submitted successfully. You may update it any number of times while the auction remains open and before its deadline; each update must be higher."
                db.session.commit()
                flash(message,"success")
        except (ValueError, InvalidOperation) as exc:
            db.session.rollback()
            flash(str(exc) or "Please enter a valid whole rupee bid amount.","danger")
        except Exception:
            db.session.rollback()
            flash("Please enter a valid whole rupee bid amount.","danger")
    return redirect(url_for("auctions"))

@app.route("/admin/auction/<int:aid>/close",methods=["POST"])
@login_required
def close_auction(aid):
    admin_required()
    a=db.session.get(AuctionRound,aid) or abort(404)
    if a.status!="open":
        flash("Auction is not open.","warning")
    else:
        bids=Bid.query.filter_by(auction_id=aid,status="valid").order_by(Bid.amount.desc(),Bid.created_at.asc(),Bid.id.asc()).all()
        a.status="closed"
        a.closed_at=datetime.utcnow()
        a.selected_bid_id=bids[0].id if bids else None
        if bids:
            for b in bids:
                b.status="selected" if b.id==bids[0].id else "not_selected"
            # Close immediately finalizes the highest bid and applies equal discount shares
            # to this month's installments (never to another month).
            gross=money(a.scheme.monthly_installment*a.scheme.total_members)
            payout=max(Decimal("0.00"),money(gross-bids[0].amount))
            winner=WinningBid(
                member_id=bids[0].member_id,scheme_id=a.scheme_id,auction_id=aid,
                bid_id=bids[0].id,amount=bids[0].amount,payout_amount=payout,approved=False
            )
            db.session.add(winner)
            db.session.flush()
            db.session.add(Payout(winning_id=winner.id,amount=payout))
            distribute_winning_discount(winner)
            flash(f"Auction closed. Highest bid: {bids[0].member.user.full_name}, ₹{bids[0].amount}. Equal discount shares have been applied to {a.period} installments only.","success")
        else:
            flash("Auction closed with no valid bids. No discount was available for this month.","warning")
        for inst in Installment.query.join(SchemeMember).filter(SchemeMember.scheme_id==a.scheme_id,Installment.period==a.period,Installment.status!="paid").all():
            inst.payment_deadline=a.closed_at+timedelta(days=2)
            inst.status="pending"
        db.session.commit()
    return redirect(url_for("auctions"))

@app.route("/admin/auction/<int:aid>/approve-result",methods=["POST"])
@login_required
def approve_auction_result(aid):
    admin_required()
    a=db.session.get(AuctionRound,aid) or abort(404)
    if a.status!="closed" or not a.selected_bid_id:
        flash("Close the auction and select a valid highest bid first.","danger")
        return redirect(url_for("auctions"))
    if WinningBid.query.filter_by(auction_id=aid).first():
        flash("This auction result has already been approved.","warning")
        return redirect(url_for("winners"))
    bid=db.session.get(Bid,a.selected_bid_id) or abort(404)
    if WinningBid.query.filter_by(member_id=bid.member_id,scheme_id=a.scheme_id).first():
        flash("Selected member has already won in this scheme. Reopen this auction and close it with another eligible bidder.","danger")
        return redirect(url_for("auctions"))
    gross=money(a.scheme.monthly_installment*a.scheme.total_members)
    payout=max(Decimal("0.00"),money(gross-bid.amount))
    winner=WinningBid(member_id=bid.member_id,scheme_id=a.scheme_id,auction_id=aid,bid_id=bid.id,amount=bid.amount,payout_amount=payout)
    db.session.add(winner)
    db.session.flush()
    db.session.add(Payout(winning_id=winner.id,amount=payout))
    db.session.commit()
    flash("Winning result approved. Now approve the winner on the Winning Bids page to distribute discount credits.","success")
    return redirect(url_for("winners"))

@app.route("/admin/winners")
@login_required
def winners():
    admin_required(); return render_template("winners.html",winners=WinningBid.query.order_by(WinningBid.id.desc()).all(),w_payouts=Payout.query.all())
@app.route("/admin/winner/<int:wid>/approve",methods=["POST"])
@login_required
def approve_winner(wid):
    admin_required(); w=db.session.get(WinningBid,wid) or abort(404)
    if w.approved:
        flash("Monthly discount distribution has already been completed.","warning")
    else:
        distribute_winning_discount(w)
        db.session.commit()
        flash(f"Equal discount shares applied to {w.auction.period} installments only. Unused monthly discount does not carry forward.","success")
    return redirect(url_for("winners"))
@app.route("/admin/payout/<int:pid>/settlement",methods=["POST"])
@login_required
def update_payout_settlement(pid):
    admin_required()
    payout=db.session.get(Payout,pid) or abort(404)
    status=request.form.get("status", "pending").strip().lower()
    if status not in {"pending", "paid", "failed", "cancelled"}:
        abort(400)
    raw_date=request.form.get("settled_at", "").strip()
    try:
        settled_at=datetime.strptime(raw_date, "%Y-%m-%dT%H:%M") if raw_date else None
    except ValueError:
        flash("Invalid payout settlement date/time.", "danger")
        return redirect(url_for("winners"))
    if status=="paid" and settled_at is None:
        settled_at=datetime.utcnow()
    payout.status=status
    payout.processed_at=settled_at if status=="paid" else None
    payout.reference=request.form.get("reference", "").strip() or None
    db.session.add(AuditLog(actor_id=current_user.id,action="payout_settlement_updated",details=f"Payout {payout.id}: status={status}, settled_at={settled_at}"))
    db.session.commit()
    flash("Payout settlement status and date updated.", "success")
    return redirect(url_for("winners"))

@app.route("/admin/payout/<int:pid>/paid",methods=["POST"])
@login_required
def payout_paid(pid):
    admin_required(); p=db.session.get(Payout,pid) or abort(404); p.status="paid"; p.reference=request.form.get("reference","SIMULATED"); p.processed_at=datetime.utcnow(); db.session.commit(); flash("Payout marked as simulated/paid for testing. No bank transfer was made.","success"); return redirect(url_for("winners"))

@app.route("/my-bids")
@login_required
def my_bids():
    mids=[m.id for m in SchemeMember.query.filter_by(user_id=current_user.id).all()]
    bids=Bid.query.filter(Bid.member_id.in_(mids)).order_by(Bid.created_at.desc()).all() if mids else []
    wins=WinningBid.query.filter(WinningBid.member_id.in_(mids)).all() if mids else []
    return render_template("my_bids.html",bids=bids,wins=wins)

@app.route("/admin/reports")
@login_required
def reports():
    admin_required()
    return render_template("reports.html",payments=Payment.query.order_by(Payment.id.desc()).all(),winners=WinningBid.query.all(),penalties=Penalty.query.all(),discounts=DiscountDistribution.query.all())
@app.route("/admin/winners-export.csv")
@login_required
def export_winners_csv():
    admin_required()
    import io
    output=io.StringIO()
    writer=csv.writer(output)
    writer.writerow(["Winner","Scheme","Bid Amount","Winning Date","Net Payout","Payout Status","Payout Reference","Payout Settled Date"])
    winners=WinningBid.query.order_by(WinningBid.id.desc()).all()
    payouts={p.winning_id:p for p in Payout.query.all()}
    for winner in winners:
        payout=payouts.get(winner.id)
        writer.writerow([
            winner.member.user.full_name,
            winner.scheme.name,
            str(winner.amount),
            winner.created_at,
            str(winner.payout_amount),
            payout.status if payout else "not_created",
            payout.reference if payout else "",
            payout.processed_at if payout else ""
        ])
    response=make_response(output.getvalue())
    response.headers["Content-Type"]="text/csv"
    response.headers["Content-Disposition"]="attachment; filename=winning_bids_payouts_report.csv"
    return response

@app.route("/admin/export.csv")
@login_required
def export_csv():
    admin_required(); out=BytesIO(); import io
    s=io.StringIO(); w=csv.writer(s); w.writerow(["Payment ID","Customer","Amount","Status","Mode","Created","Payment Settled Date"])
    for p in Payment.query.all(): w.writerow([p.id,p.user.full_name,str(p.amount),p.status,p.mode,p.created_at,p.settled_at])
    resp=make_response(s.getvalue()); resp.headers["Content-Type"]="text/csv"; resp.headers["Content-Disposition"]="attachment; filename=payments_report.csv"; return resp


@app.route("/admin/database-backups", methods=["GET", "POST"])
@login_required
def database_backups():
    admin_required()
    if request.method == "POST" and request.form.get("action") == "backup":
        try:
            backup_path = create_database_backup("manual")
            flash(f"Database backup created: {backup_path.name}", "success")
        except Exception as exc:
            app.logger.exception("Database backup failed")
            flash(f"Could not create database backup: {exc}", "danger")
        return redirect(url_for("database_backups"))
    return render_template("database_backups.html", backups=get_database_backups())


@app.route("/admin/database-backups/download/<path:filename>")
@login_required
def download_database_backup(filename):
    admin_required()
    safe_name = secure_filename(filename)
    if safe_name != filename or not safe_name.endswith(".db"):
        abort(404)
    path = (BACKUP_DIR / safe_name).resolve()
    if path.parent != BACKUP_DIR.resolve() or not path.is_file():
        abort(404)
    return send_file(path, as_attachment=True, download_name=safe_name, mimetype="application/x-sqlite3")


@app.route("/admin/database-backups/restore", methods=["POST"])
@login_required
def restore_database_backup():
    admin_required()
    uploaded = request.files.get("backup_file")
    if not uploaded or not uploaded.filename:
        flash("Select a SQLite backup file to restore.", "danger")
        return redirect(url_for("database_backups"))
    original_name = secure_filename(uploaded.filename)
    if not original_name.lower().endswith((".db", ".sqlite", ".sqlite3")):
        flash("Only .db, .sqlite, or .sqlite3 files are accepted.", "danger")
        return redirect(url_for("database_backups"))

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    candidate = BACKUP_DIR / f"restore_upload_{stamp}.tmp"
    try:
        # Persist the upload and close Werkzeug's stream before SQLite opens it.
        uploaded.save(str(candidate))
        uploaded.close()

        # Validate the uploaded SQLite database and required Samuh schema.
        with sqlite3.connect(str(candidate), timeout=30) as check_db:
            integrity = check_db.execute("PRAGMA integrity_check").fetchone()
            tables = {row[0] for row in check_db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
        required_tables = {"user", "chit_fund_scheme", "scheme_member", "installment"}
        if not integrity or integrity[0] != "ok" or not required_tables.issubset(tables):
            raise ValueError("The uploaded file is not a valid Samuh SQLite database backup.")

        # Save a recoverable snapshot of the current live database first.
        safety_backup = create_database_backup("pre_restore")

        # Release all SQLAlchemy-managed connections before writing the live DB.
        db.session.remove()
        db.engine.dispose()

        # Restore INTO the existing SQLite file using SQLite's backup API.
        # This avoids os.replace/rename, which Windows may reject with
        # WinError 5 when the target database is held by another handle.
        # SQLite's backup API also safely replaces the destination contents.
        with sqlite3.connect(str(candidate), timeout=60) as source_db:
            with sqlite3.connect(str(DATABASE_FILE), timeout=60) as destination_db:
                source_db.backup(destination_db)
                destination_db.commit()

        # Verify the live database after restoration before reporting success.
        with sqlite3.connect(str(DATABASE_FILE), timeout=30) as restored_db:
            restored_integrity = restored_db.execute("PRAGMA integrity_check").fetchone()
            restored_tables = {row[0] for row in restored_db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
        if not restored_integrity or restored_integrity[0] != "ok" or not required_tables.issubset(restored_tables):
            raise ValueError("The restored database did not pass post-restore validation. Use the pre-restore backup to recover.")

        flash(
            f"Database restored successfully from {original_name}. Previous database saved as {safety_backup.name}.",
            "success"
        )
    except Exception as exc:
        app.logger.exception("Database restore failed")
        flash(f"Database restore failed: {exc}", "danger")
    finally:
        try:
            uploaded.close()
        except Exception:
            pass
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            app.logger.warning("Could not remove temporary restore upload: %s", candidate)
    return redirect(url_for("database_backups"))

DEFAULT_RULE_BOOK = """SAMUH FUND SCHEME – RULES & REGULATIONS

1. SCHEME REGISTRATION
1. Each scheme will have a predefined total scheme amount.
2. Each scheme will have a fixed number of members.
3. The scheme duration will be fixed at creation.
4. The monthly installment is Total Scheme Amount ÷ Scheme Duration.
5. Members must register and receive administrator approval before participating.
6. Members must provide accurate registration and contact information.

2. MONTHLY CONTRIBUTION RULES
1. Every approved member must pay the applicable monthly installment.
2. Installments must be paid within the deadline specified by the administrator.
3. Members should retain payment confirmations or transaction references.
4. Payment status is recorded in Samuh.
5. Members can view installment and payment history on their dashboard.

3. MONTHLY BIDDING RULES
1. One auction is conducted for each scheme each month, except the final month.
2. Only approved members who have not previously won that scheme may bid.
3. Minimum Bid = 1% × Total Scheme Amount × Remaining Scheme Months.
4. There is no maximum bid limit.
5. Bids are accepted only while the auction is active.
6. The highest valid bid wins; ties are decided by the earliest submitted bid.
7. Members can view the current highest bid and bidder name.
8. Bids cannot be submitted or modified after the auction deadline.
9. The administrator closes the auction after the deadline to finalize the result.
10. Bids must be in whole rupees; paise/decimal bids are not allowed.
11. Every new or updated bid must be at least ₹1 higher than the current highest valid bid (or the member's previous bid when that is higher). Same or lower bids are rejected.

4. WINNER SELECTION RULES
1. The member offering the highest valid bid is selected as the monthly winner.
2. A member can win only once in the same scheme.
3. A selected winner is not eligible for future bidding in that scheme.
4. Winning results are recorded in Samuh.
5. Members can view winning details through their dashboards.

5. DISCOUNT DISTRIBUTION RULES
1. The winning bid is treated as the monthly discount pool.
2. The discount is distributed equally among all scheme members.
3. The discount is adjusted against the installment for the same month only.
4. Discount is not carried forward to subsequent months.
5. Individual Discount = Winning Bid Amount ÷ Total Scheme Members.
6. Net Installment = Monthly Installment − Individual Discount.

6. WINNER PAYOUT RULES
1. Winner Payout = (Monthly Installment × Total Scheme Members) − Winning Bid Amount.
2. The payout is recorded after the auction is finalized.
3. The administrator updates payout status and settlement date.
4. The administrator may record a payment reference.
5. Members can view payout amount, status and settlement date on their dashboard.
6. Pending means settlement has not been confirmed.
7. Paid status should be supported by the relevant payment reference where applicable.

7. FINAL MONTH – AUTOMATIC WINNER RULES
1. No bidding is conducted in the final month.
2. The only approved member who has not won earlier automatically becomes the final-month winner.
3. The final winner receives the full scheme pool.
4. Final Payout = Monthly Installment × Total Scheme Members.
5. No winning-bid deduction applies in the final month.
6. The final winner and payout are recorded in Samuh.
7. The administrator updates final payout status and settlement date.
8. Final settlement proceeds only when exactly one eligible non-winning member remains.

8. GENERAL RULES
1. Members must follow scheme rules throughout its duration.
2. Members must provide correct information and meet payment commitments.
3. Members should contact the administrator about incorrect payment, bid or payout records.
4. Financial record corrections may be made only by an authorized administrator.
5. Members must not share login credentials.
6. Scheme activity should be recorded in Samuh.
7. Rule changes should be communicated to members before taking effect.

9. IMPORTANT FINANCIAL AND LEGAL DISCLAIMER
1. Samuh manages scheme membership, bidding, installments and payout records.
2. Recording a payment or payout in the application does not itself transfer money.
3. Actual payments and payouts must be completed through the agreed payment method and verified separately.
4. The scheme operator must obtain legal and regulatory advice and comply with applicable Indian laws before operating a real-money scheme.
5. These rules should be formally reviewed and accepted by all members before joining.

MEMBER ACKNOWLEDGEMENT
I confirm that I have read and understood the Samuh scheme rules and agree to follow the applicable terms and conditions.

Member Name: ______________________________
Scheme Name: ______________________________
Date: _____________________________________
Signature: _________________________________
Administrator Signature: ____________________


12. ADMINISTRATOR SHARE AND SECOND-MONTH SETTLEMENT
1. Every scheme includes exactly one administrator share within the total member capacity; it is not an additional share.
2. Example: a scheme with 5 total shares consists of 1 administrator share and 4 customer shares.
3. The administrator share is automatically approved when the administrator creates the scheme.
4. The administrator share is included in monthly installment generation and scheme pool calculations.
5. No bidding or auction will be conducted in the second month.
6. In the second month, the full monthly scheme pool (Monthly Installment × Total Scheme Shares) is allocated to the administrator share.
7. The second-month administrator payout is recorded in the administrator's internal Samuh ledger and in Winning Bids & Payouts. External money transfer is not performed by this ledger entry.
8. The administrator share does not participate in customer bidding.
9. Existing schemes must reserve one place within their current total capacity for the administrator before the second-month settlement can be processed.
"""

@app.route("/rules", methods=["GET", "POST"])
@login_required
def rules():
    rule_key = "fund_scheme_rule_book"
    record = AdminSettings.query.filter_by(setting_key=rule_key).first()
    default_rules = DEFAULT_RULE_BOOK
    if request.method == "POST":
        admin_required()
        content = request.form.get("rule_content", "").strip()
        if not content:
            flash("Rule book cannot be empty.", "danger")
        elif len(content) > 50000:
            flash("Rule book is too long (maximum 50,000 characters).", "danger")
        else:
            if record is None:
                record = AdminSettings(setting_key=rule_key, setting_value=content)
                db.session.add(record)
            else:
                record.setting_value = content
            db.session.add(AuditLog(actor_id=current_user.id, action="update_rule_book",
                                    details="Administrator updated the Samuh Fund Scheme Rule Book"))
            db.session.commit()
            flash("Scheme rule book updated successfully.", "success")
            return redirect(url_for("rules"))
    content = record.setting_value if record else default_rules
    return render_template("rules.html", rule_content=content)



@app.route("/payments", methods=["GET", "POST"])
@login_required
def payment_instructions():
    admin_required_flag = current_user.role == "admin"
    if request.method == "POST":
        admin_required()
        mobile = (request.form.get("upi_mobile") or "").strip()
        if not mobile.isdigit() or len(mobile) < 10 or len(mobile) > 13:
            flash("Enter a valid UPI-linked mobile number.", "danger")
            return redirect(url_for("payment_instructions"))
        qr = request.files.get("upi_qr")
        if qr and qr.filename:
            ext = Path(secure_filename(qr.filename)).suffix.lower()
            if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
                flash("Upload the UPI QR code as PNG, JPG, JPEG or WEBP.", "danger")
                return redirect(url_for("payment_instructions"))
            upload_dir = Path(app.static_folder) / "uploads"
            upload_dir.mkdir(parents=True, exist_ok=True)
            filename = f"samuh_upi_qr{ext}"
            # Remove older QR variants so only the current admin QR is exposed.
            for old in upload_dir.glob("samuh_upi_qr.*"):
                try: old.unlink()
                except OSError: pass
            qr.save(str(upload_dir / filename))
            _save_admin_setting("upi_qr_filename", filename)
        _save_admin_setting("upi_mobile", mobile)
        db.session.add(AuditLog(actor_id=current_user.id, action="update_upi_payment_settings",
                                details="Administrator updated UPI payment instructions"))
        db.session.commit()
        flash("UPI payment instructions updated.", "success")
        return redirect(url_for("payment_instructions"))
    mobile = _get_admin_setting("upi_mobile", "7011614052")
    qr_filename = _get_admin_setting("upi_qr_filename", "")
    qr_path = Path(app.static_folder) / "uploads" / qr_filename if qr_filename else None
    if qr_path and not qr_path.is_file(): qr_filename = ""
    return render_template("payments.html", upi_mobile=mobile, upi_qr_filename=qr_filename, is_admin=admin_required_flag)

def _get_admin_setting(key, default=""):
    row = AdminSettings.query.filter_by(setting_key=key).first()
    return row.setting_value if row else default

def _save_admin_setting(key, value):
    row = AdminSettings.query.filter_by(setting_key=key).first()
    if row is None:
        db.session.add(AdminSettings(setting_key=key, setting_value=value))
    else:
        row.setting_value = value

@app.route("/health")
def health(): return {"status":"ok"}
if __name__=="__main__": app.run(debug=True)
