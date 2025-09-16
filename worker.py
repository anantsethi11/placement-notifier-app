from app import app, periodic_check_trigger, scheduler

# This worker file is what Render will run for the background task.
# It imports the scheduler and the trigger function from your main app.py

with app.app_context():
    print("Starting background worker...")
    # Schedule the periodic check for all users every 15 minutes
    scheduler.add_job(
        periodic_check_trigger, 
        'interval', 
        minutes=15, 
        id='all_users_periodic_check', 
        replace_existing=True
    )
    scheduler.start()