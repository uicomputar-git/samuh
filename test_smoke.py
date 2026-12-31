from app import app, db
from models import *
from werkzeug.security import check_password_hash
with app.app_context():
    db.drop_all(); db.create_all()
    admin=User(full_name="Admin",mobile="9999999999",password_hash="x",role="admin")
    db.session.add(admin); db.session.commit()
    assert User.query.filter_by(mobile="9999999999").first().role=="admin"
    print("Database model smoke test passed.")
