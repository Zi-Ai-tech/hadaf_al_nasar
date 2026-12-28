from app import create_app, db
from app.models import User, UserType
from werkzeug.security import generate_password_hash

app = create_app()

with app.app_context():
    db.create_all()

    if not User.query.filter_by(username='admin').first():
        admin_user = User(
            username='admin',
            password_hash=generate_password_hash('admin123'),
            user_type=UserType.ADMIN
        )
        db.session.add(admin_user)
        db.session.commit()
        print("Database initialized and admin user created!")
    else:
        print("Admin user already exists.")
