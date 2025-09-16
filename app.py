import os
import base64
import json
import requests
import pandas as pd
from io import BytesIO
from datetime import datetime, timedelta

from flask import Flask, redirect, url_for, session, request, flash, render_template
from flask_migrate import Migrate
from oauthlib.oauth2 import WebApplicationClient
from requests_oauthlib import OAuth2Session
from google.oauth2.credentials import Credentials as GoogleCredentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from dotenv import load_dotenv
from apscheduler.schedulers.background import BackgroundScheduler

# Load environment variables
load_dotenv()
os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'
# --- App Configuration ---
app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///placement_notifier.db' # Use SQLite for simplicity
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Initialize extensions
from models import db, User
db.init_app(app)
migrate = Migrate(app, db)

# Google OAuth Configuration
GOOGLE_CLIENT_ID = os.getenv('GOOGLE_CLIENT_ID')
GOOGLE_CLIENT_SECRET = os.getenv('GOOGLE_CLIENT_SECRET')
GOOGLE_DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/gmail.modify", # To read and mark as read
]

# Telegram Configuration
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')


# --- Helper Functions ---
def get_google_provider_cfg():
    return requests.get(GOOGLE_DISCOVERY_URL).json()

def send_telegram_notification(chat_id, subject, sender):
    """Sends a notification message to a specific Telegram chat ID."""
    if not TELEGRAM_BOT_TOKEN or not chat_id:
        print("Telegram bot token or chat ID is missing. Cannot send notification.")
        return

    message = f"🚨 *Placement Alert!* 🚨\n\nYour details were found in an email:\n\n*From:* {sender}\n*Subject:* {subject}"
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        'chat_id': chat_id,
        'text': message,
        'parse_mode': 'Markdown'
    }
    try:
        response = requests.post(url, json=payload)
        if response.status_code == 200:
            print(f"✅ Notification sent to {chat_id} successfully!")
        else:
            print(f"❌ Failed to send notification to {chat_id}: {response.text}")
    except Exception as e:
        print(f"❌ Error sending notification to {chat_id}: {e}")

def get_gmail_service(user):
    """Returns an authenticated Gmail service for a given user."""
    creds = GoogleCredentials(
        token=user.access_token,
        refresh_token=user.refresh_token,
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        token_uri=get_google_provider_cfg()["token_endpoint"]
    )
    
    # If the access token is expired, refresh it
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(requests.Request())
            # Update user tokens in DB
            user.access_token = creds.token
            user.refresh_token = creds.refresh_token
            user.expires_at = datetime.fromtimestamp(creds.expiry.timestamp())
            db.session.commit()
        except Exception as e:
            print(f"Error refreshing token for user {user.email}: {e}")
            return None # Indicate failure to get service

    return build('gmail', 'v1', credentials=creds)

def search_excel_file(file_data, search_terms):
    """Reads an Excel file from memory and searches for the terms."""
    try:
        df = pd.read_excel(BytesIO(file_data))
        for col in df.columns:
            # Convert column to string type before searching
            if df[col].astype(str).str.contains(search_terms, case=False, na=False).any():
                return True
    except Exception as e:
        print(f"Could not read Excel file: {e}")
    return False

def check_user_emails(user_id):
    """Performs email check for a specific user."""
    with app.app_context(): # Essential for background tasks to access Flask app
        user = User.query.get(user_id)
        if not user or not user.is_active or not user.search_terms or not user.sender_email or not user.telegram_chat_id:
            print(f"Skipping user {user_id}: Inactive or missing settings.")
            return

        print(f"Checking emails for user: {user.email}")
        service = get_gmail_service(user)
        if not service:
            print(f"Could not get Gmail service for user {user.email}. Skipping.")
            return

        # These are the NEW lines
        # Split the sender emails string by comma and remove any extra whitespace
        senders = [sender.strip() for sender in user.sender_email.split(',')]
        # Join the emails with " OR " and format for Gmail search
        from_query = " OR ".join(senders)
        query = f'is:unread from:({from_query})'
        try:
            results = service.users().messages().list(userId='me', q=query).execute()
            messages = results.get('messages', [])

            if not messages:
                print(f"No new unread emails from {user.sender_email} for {user.email}.")
            else:
                print(f"Found {len(messages)} new email(s) for {user.email}. Processing...")

                for message in messages:
                    msg = service.users().messages().get(userId='me', id=message['id'], format='full').execute()
                    payload = msg['payload']
                    
                    headers = payload.get("headers")
                    subject = next((h['value'] for h in headers if h['name'] == 'Subject'), "No Subject")
                    sender = next((h['value'] for h in headers if h['name'] == 'From'), "Unknown Sender")

                    print(f"  Scanning email: '{subject}' for {user.email}")
                    found_match = False
                    
                    # Check attachments
                    if 'parts' in payload:
                        for part in payload['parts']:
                            if part.get('filename') and part['filename'].endswith(('.xlsx', '.xls', '.csv')):
                                print(f"    -> Found attachment: {part['filename']}")
                                attachment_id = part['body'].get('attachmentId')
                                attachment_data = service.users().messages().attachments().get(
                                    userId='me', messageId=message['id'], id=attachment_id
                                ).execute()
                                file_data = base64.urlsafe_b64decode(attachment_data['data'].encode('UTF-8'))
                                
                                if search_excel_file(file_data, user.search_terms):
                                    print(f"    🎉 MATCH FOUND for {user.email} in attachment '{part['filename']}'!")
                                    found_match = True
                                    break 
                    
                    # If a match was found, send notification and mark as read
                    if found_match:
                        send_telegram_notification(user.telegram_chat_id, subject, sender)
                        service.users().messages().modify(
                            userId='me', id=message['id'], body={'removeLabelIds': ['UNREAD']}
                        ).execute()
                        print(f"  Email marked as read for {user.email}.")
                    else:
                        print(f"  -> No match found for {user.email} in attachments. Leaving email unread.")

            user.last_checked = datetime.utcnow()
            db.session.commit()
            print(f"Finished checking emails for user: {user.email}")

        except HttpError as error:
            print(f"An API error occurred for user {user.email}: {error}")
            # Potentially disable user or send an admin notification if token is invalid
        except Exception as e:
            print(f"An unexpected error occurred for user {user.email}: {e}")

# --- Background Scheduler ---
scheduler = BackgroundScheduler()

def schedule_all_users_check():
    """Schedules email checks for all active users."""
    print("Scheduling email checks for all active users...")
    with app.app_context():
        users = User.query.filter_by(is_active=True).all()
        for user in users:
            # We add a job for each user, allowing for more granular control if needed
            # For simplicity, let's just call check_user_emails directly in a loop
            # A more robust solution for many users would involve a queue (e.g., Celery)
            # For now, we call it in a thread for each user
            scheduler.add_job(check_user_emails, 'date', run_date=datetime.now() + timedelta(seconds=1), args=[user.id])
            
# This function will run periodically to trigger checks for *all* users
def periodic_check_trigger():
    print("Triggering periodic check for all users...")
    with app.app_context():
        active_users = User.query.filter_by(is_active=True).all()
        for user in active_users:
            # Add a job for each active user
            scheduler.add_job(check_user_emails, 'date', run_date=datetime.now() + timedelta(seconds=5), args=[user.id])
            
# Schedule the periodic check for all users (e.g., every 15 minutes)
# scheduler.add_job(periodic_check_trigger, 'interval', minutes=15)


# --- Flask Routes ---
@app.route('/')
def index():
    return render_template('index.html', user_email=session.get('email'))

@app.route('/login')
def login():
    google_provider_cfg = get_google_provider_cfg()
    authorization_endpoint = google_provider_cfg["authorization_endpoint"]

    client = WebApplicationClient(GOOGLE_CLIENT_ID)
    request_uri = client.prepare_request_uri(
        authorization_endpoint,
        redirect_uri=request.base_url + "/callback",
        scope=GOOGLE_SCOPES,
        prompt="consent", # Important to get refresh token on first login
        access_type="offline" # Important to get refresh token
    )
    return redirect(request_uri)

@app.route('/login/callback')
def callback():
    google_provider_cfg = get_google_provider_cfg()
    token_endpoint = google_provider_cfg["token_endpoint"]

    client = WebApplicationClient(GOOGLE_CLIENT_ID)
    request_url = request.url
    if "code" not in request_url:
        flash("Google login failed. No authorization code received.", "error")
        return redirect(url_for('index'))

    # Prepare and send a request to get tokens
    token_url, headers, body = client.prepare_token_request(
        token_endpoint,
        authorization_response=request_url,
        redirect_url=request.base_url,
        code=request.args.get("code")
    )
    token_response = requests.post(
        token_url,
        headers=headers,
        data=body,
        auth=(GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET),
    )

    client.parse_request_body_response(json.dumps(token_response.json()))

    userinfo_endpoint = google_provider_cfg["userinfo_endpoint"]
    uri, headers, body = client.add_token(userinfo_endpoint)
    userinfo_response = requests.get(uri, headers=headers, data=body)
    
    if userinfo_response.status_code != 200:
        flash("Google login failed. Could not fetch user information.", "error")
        return redirect(url_for('index'))

    userinfo = userinfo_response.json()
    users_email = userinfo["email"]
    users_name = userinfo.get("name", users_email)
    google_id = userinfo["sub"] # Unique Google ID

    # Store user info and tokens in session and database
    session['google_id'] = google_id
    session['name'] = users_name
    session['email'] = users_email
    session['access_token'] = client.token['access_token']
    session['refresh_token'] = client.token.get('refresh_token') # Refresh token might not be present every time
    session['expires_at'] = datetime.utcnow() + timedelta(seconds=client.token['expires_in'])

    # Update or create user in database
    user = User.query.filter_by(google_id=google_id).first()
    if user:
        user.access_token = session['access_token']
        user.refresh_token = session['refresh_token'] or user.refresh_token # Keep existing if new not provided
        user.expires_at = session['expires_at']
        user.updated_at = datetime.utcnow()
    else:
        user = User(
            google_id=google_id,
            name=users_name,
            email=users_email,
            access_token=session['access_token'],
            refresh_token=session['refresh_token'],
            expires_at=session['expires_at']
        )
        db.session.add(user)
    db.session.commit()

    flash(f"Logged in as {users_email}!", "success")
    return redirect(url_for('settings'))

@app.route('/settings', methods=['GET', 'POST'])
def settings():
    if 'google_id' not in session:
        flash("Please log in to access settings.", "warning")
        return redirect(url_for('index'))

    user = User.query.filter_by(google_id=session['google_id']).first()
    if not user:
        flash("User not found in database. Please re-login.", "error")
        return redirect(url_for('logout'))

    if request.method == 'POST':
        user.search_terms = request.form.get('search_terms')
        user.sender_email = request.form.get('sender_email')
        user.telegram_chat_id = request.form.get('telegram_chat_id')
        user.is_active = 'is_active' in request.form # Checkbox value

        db.session.commit()
        flash("Settings updated successfully!", "success")
        return redirect(url_for('settings'))

    return render_template('settings.html', user=user)

@app.route('/logout')
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for('index'))

# --- Database Initialization on First Run ---
with app.app_context():
    db.create_all() # Ensure tables exist
    # If using Flask-Migrate, run 'flask db init', 'flask db migrate', 'flask db upgrade' instead

# --- Scheduler Start ---
# if __name__ == '__main__':
#     # Start the scheduler in a non-blocking way
#     scheduler.start()
    
#     # Add a job to check all users every 15 minutes
#     # This job will loop through all active users and schedule individual checks
#     # For a real production system, use a proper task queue (Celery, Redis Queue)
#     scheduler.add_job(periodic_check_trigger, 'interval', minutes=15, id='all_users_periodic_check', replace_existing=True)

#     app.run(debug=True) # debug=True is for development. Use gunicorn for production.