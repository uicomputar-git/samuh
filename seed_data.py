from app import app, db
from models import *
from werkzeug.security import generate_password_hash
from datetime import date

with app.app_context():
    db.drop_all()
    db.create_all()
    admin=User(full_name="System Admin",mobile="9999999999",
               password_hash=generate_password_hash("Admin@123"),role="admin")
    users=[
        User(full_name=f"Sample Customer {i}",mobile=f"987654321{i-1}",
             password_hash=generate_password_hash("User@123"))
        for i in range(1,6)
    ]
    scheme=ChitFundScheme(
        name="Samuh 5-Month Example",code="SAMUH5",
        total_scheme_amount=50000,monthly_installment=10000,
        total_members=5,duration_months=5,
        due_day=5,fixed_penalty=50,
        grace_days=3,start_date=date.today().replace(day=1)
    )
    db.session.add(admin)
    db.session.add_all(users)
    db.session.add(scheme)
    db.session.flush()
    members=[]
    for user in users:
        member=SchemeMember(user_id=user.id,scheme_id=scheme.id,status="approved")
        db.session.add(member)
        members.append(member)
    db.session.flush()
    period=date.today().strftime("%Y-%m")
    due=date.today().replace(day=5)
    for member in members:
        db.session.add(Installment(
            member_id=member.id,period=period,amount=scheme.monthly_installment,
            due_date=due,status="pending"
        ))
    db.session.commit()
    print("Sample data created.")
    print("Admin: 9999999999 / Admin@123")
    print("Customers: 9876543210-9876543214 / User@123")
