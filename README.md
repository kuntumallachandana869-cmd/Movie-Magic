# Movie Magic

A local-first Flask movie ticket booking demo with optional DynamoDB and SNS integrations.

## Run locally (Windows / VS Code)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
$env:MOVIE_MAGIC_MODE = "local"
$env:FLASK_SECRET_KEY = "use-a-random-secret-for-your-machine"
python app.py
```

Open <http://127.0.0.1:5000>. Local mode stores accounts and bookings in `instance\movie_magic.sqlite3`; no AWS credentials are needed. Sample movies are built in. Create an account with a valid email and a password of at least eight characters.

Run the automated flow tests with:

```powershell
python -m unittest discover -s tests -v
```

## AWS deployment configuration (not needed for local use)

Set `MOVIE_MAGIC_MODE=aws`, `AWS_REGION` (or `AWS_DEFAULT_REGION`), and the three DynamoDB table names. Provide AWS credentials through an IAM role or the standard AWS credential chain; do not put credentials in source files. The app expects:

- Users table: partition key `email` (String).
- Bookings table: partition key `booking_id` (String).
- Seats table: partition key `seat_key` (String). The app creates a key of `movie_id|show_date|seat`.

The app's execution role needs read/write access to those tables plus `sns:Publish` and `sns:Subscribe` permission for the configured topic. Set `SNS_TOPIC_ARN` to enable booking notifications. On signup, the app requests an email subscription with a message-attribute filter for that user; each user must confirm SNS's subscription email before notifications are delivered. The AWS seat availability display uses a table scan, so add a suitable index and update the query before using this demo at scale.

Set `FLASK_SECRET_KEY` to a cryptographically random secret, and enable `SESSION_COOKIE_SECURE=true` behind HTTPS. Do not expose Flask's development server in production. For production on Linux, use Gunicorn behind Nginx; this project does not configure or deploy EC2.

## Routes

- `/` movie list and search
- `/register`, `/login`, `/logout`
- `/movies/<movie_id>` details
- `/movies/<movie_id>/seats` selection and booking
- `/bookings/<booking_id>` confirmation
- `/history` signed-in booking history
