from datetime import datetime
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    google_id = db.Column(db.String(120), unique=True, nullable=False)
    name = db.Column(db.String(80), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    
    # Google API tokens
    access_token = db.Column(db.String(500), nullable=False)
    refresh_token = db.Column(db.String(500), nullable=True) # Refresh token might not always be present for short-lived access
    expires_at = db.Column(db.DateTime, nullable=False)

    # User-specific notification settings
    search_terms = db.Column(db.String(250), nullable=True) # e.g., "Your Name|19BCE1234"
    sender_email = db.Column(db.String(120), nullable=True) # e.g., "placements@college.edu"
    telegram_chat_id = db.Column(db.String(120), nullable=True)

    is_active = db.Column(db.Boolean, default=True) # To enable/disable checks for a user
    last_checked = db.Column(db.DateTime, default=datetime.utcnow) # When their emails were last scanned
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f'<User {self.email}>'