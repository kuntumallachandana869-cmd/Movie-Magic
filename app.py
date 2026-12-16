import logging
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime
from decimal import Decimal
from functools import wraps
from pathlib import Path

from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import boto3
    from boto3.dynamodb.types import TypeSerializer
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:
    boto3 = None
    TypeSerializer = None
    BotoCoreError = Exception
    ClientError = Exception


BASE_DIR = Path(__file__).resolve().parent
MOVIES = [
    {
        "id": "starlight",
        "title": "Starlight Run",
        "genre": "Sci-Fi",
        "rating": "PG-13",
        "duration": "2h 08m",
        "price": 14.00,
        "summary": "A daring pilot races across the galaxy to bring a lost colony home.",
        "color": "violet",
    },
    {
        "id": "midnight",
        "title": "Midnight in Montrose",
        "genre": "Mystery",
        "rating": "PG-13",
        "duration": "1h 52m",
        "price": 12.50,
        "summary": "One quiet city. One impossible clue. A detective with one night to solve it.",
        "color": "blue",
    },
    {
        "id": "wildwood",
        "title": "The Wildwood",
        "genre": "Adventure",
        "rating": "PG",
        "duration": "1h 46m",
        "price": 11.00,
        "summary": "Two siblings discover a hidden forest that appears on no map.",
        "color": "green",
    },
    {
        "id": "lastencore",
        "title": "The Last Encore",
        "genre": "Drama",
        "rating": "PG-13",
        "duration": "2h 01m",
        "price": 13.00,
        "summary": "A beloved band reunites for one final show and a second chance.",
        "color": "amber",
    },
]
SEATS = [f"{row}{number}" for row in "ABCDE" for number in range(1, 9)]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def create_app(test_config=None):
    app = Flask(__name__, instance_path=str(BASE_DIR / "instance"))
    app.config.from_mapping(
        SECRET_KEY=os.getenv("FLASK_SECRET_KEY", "local-development-key-change-before-deploying"),
        DATABASE=str(Path(os.getenv("MOVIE_MAGIC_DB", BASE_DIR / "instance" / "movie_magic.sqlite3"))),
        MOVIE_MAGIC_MODE=os.getenv("MOVIE_MAGIC_MODE", "local").lower(),
        AWS_REGION=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION"),
        USERS_TABLE=os.getenv("DYNAMODB_USERS_TABLE", "MovieMagicUsers"),
        BOOKINGS_TABLE=os.getenv("DYNAMODB_BOOKINGS_TABLE", "MovieMagicBookings"),
        SEATS_TABLE=os.getenv("DYNAMODB_SEATS_TABLE", "MovieMagicSeats"),
        SNS_TOPIC_ARN=os.getenv("SNS_TOPIC_ARN"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true",
    )
    if test_config:
        app.config.update(test_config)
    if app.config["MOVIE_MAGIC_MODE"] not in ("local", "aws"):
        raise ValueError("MOVIE_MAGIC_MODE must be 'local' or 'aws'.")
    if app.config["MOVIE_MAGIC_MODE"] == "aws":
        if boto3 is None:
            raise RuntimeError("AWS mode requires boto3. Install dependencies from requirements.txt.")
        if not app.config["AWS_REGION"]:
            raise RuntimeError("AWS mode requires AWS_REGION or AWS_DEFAULT_REGION.")
        app.extensions["dynamodb"] = boto3.resource("dynamodb", region_name=app.config["AWS_REGION"])
        app.extensions["sns"] = boto3.client("sns", region_name=app.config["AWS_REGION"])
    app.logger.setLevel(logging.INFO)
    @app.context_processor
    def inject_template_values():
        session.setdefault("_csrf_token", secrets.token_hex(24))
        return {"csrf_token": session["_csrf_token"], "current_year": date.today().year}

    @app.before_request
    def protect_post_requests():
        if request.method == "POST":
            submitted = request.form.get("_csrf_token", "")
            expected = session.get("_csrf_token", "")
            if not expected or not secrets.compare_digest(submitted, expected):
                abort(400, description="The form expired. Please reload the page and try again.")

    @app.errorhandler(400)
    def bad_request(error):
        return render_template("error.html", code=400, message=error.description), 400

    @app.errorhandler(404)
    def not_found(error):
        return render_template("error.html", code=404, message="That page or movie could not be found."), 404

    @app.errorhandler(500)
    def internal_error(error):
        app.logger.exception("Unhandled application error: %s", error)
        return render_template("error.html", code=500, message="Something went wrong. Please try again."), 500

    def find_movie(movie_id):
        return next((movie for movie in MOVIES if movie["id"] == movie_id), None)

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if "user_email" not in session:
                flash("Please log in to continue.", "info")
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)
        return wrapped

    @app.get("/")
    def home():
        query = request.args.get("q", "").strip()
        movies = MOVIES
        if query:
            needle = query.casefold()
            movies = [
                movie for movie in MOVIES
                if needle in movie["title"].casefold()
                or needle in movie["genre"].casefold()
                or needle in movie["summary"].casefold()
            ]
        return render_template("home.html", movies=movies, query=query)

    @app.get("/movies/<movie_id>")
    def movie_detail(movie_id):
        movie = find_movie(movie_id)
        if movie is None:
            abort(404)
        return render_template("movie_detail.html", movie=movie, today=date.today().isoformat())

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            if not name or len(name) > 100 or not EMAIL_RE.match(email):
                flash("Enter your name and a valid email address.", "danger")
            elif len(password) < 8:
                flash("Your password must be at least 8 characters.", "danger")
            else:
                try:
                    save_user(email, name, generate_password_hash(password))
                except (sqlite3.IntegrityError, ClientError) as error:
                    if isinstance(error, ClientError) and error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                        raise
                    flash("An account with that email already exists. Please log in.", "warning")
                except (BotoCoreError, sqlite3.Error):
                    app.logger.exception("Could not save new account")
                    flash("We couldn't create your account right now. Please try again.", "danger")
                else:
                    email_subscription_pending = False
                    if app.config["MOVIE_MAGIC_MODE"] == "aws" and app.config.get("SNS_TOPIC_ARN"):
                        try:
                            subscribe_confirmation_email(email)
                            email_subscription_pending = True
                        except (BotoCoreError, ClientError):
                            app.logger.exception("Account created, but SNS email subscription failed")
                    session.clear()
                    session["user_email"] = email
                    session["user_name"] = name
                    flash("Your account is ready. Enjoy the show!", "success")
                    if email_subscription_pending:
                        flash("Confirm the SNS subscription email to receive booking notifications.", "info")
                    elif app.config["MOVIE_MAGIC_MODE"] == "aws" and app.config.get("SNS_TOPIC_ARN"):
                        flash("Your account is ready, but email notifications could not be enabled.", "warning")
                    return redirect(url_for("home"))
            return render_template("auth.html", mode="register")
        return render_template("auth.html", mode="register")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            user = get_user(email)
            if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
                session.clear()
                session["user_email"] = email
                session["user_name"] = user["name"]
                flash("Welcome back!", "success")
                destination = request.args.get("next", "")
                if destination.startswith("/") and not destination.startswith("//"):
                    return redirect(destination)
                return redirect(url_for("home"))
            flash("Email or password is incorrect.", "danger")
        return render_template("auth.html", mode="login")

    @app.post("/logout")
    @login_required
    def logout():
        session.clear()
        flash("You have been logged out.", "info")
        return redirect(url_for("home"))

    @app.route("/movies/<movie_id>/seats", methods=["GET", "POST"])
    @login_required
    def seat_selection(movie_id):
        movie = find_movie(movie_id)
        if movie is None:
            abort(404)
        show_date = request.values.get("show_date", date.today().isoformat())
        try:
            selected_date = date.fromisoformat(show_date)
        except ValueError:
            flash("Choose a valid show date.", "danger")
            return redirect(url_for("movie_detail", movie_id=movie_id))
        if selected_date < date.today():
            flash("Show dates cannot be in the past.", "danger")
            return redirect(url_for("movie_detail", movie_id=movie_id))

        if request.method == "POST":
            chosen = request.form.getlist("seats")
            if not chosen or len(chosen) > 8 or any(seat not in SEATS for seat in chosen):
                flash("Choose between 1 and 8 valid seats.", "danger")
            else:
                booking = {
                    "booking_id": secrets.token_urlsafe(9),
                    "user_email": session["user_email"],
                    "movie_id": movie["id"],
                    "movie_title": movie["title"],
                    "show_date": show_date,
                    "seats": sorted(set(chosen)),
                    "total": round(movie["price"] * len(set(chosen)), 2),
                    "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
                try:
                    create_booking(booking)
                except SeatUnavailable:
                    flash("One or more selected seats were just booked. Please choose again.", "warning")
                except (BotoCoreError, ClientError, sqlite3.Error):
                    app.logger.exception("Could not create booking")
                    flash("We couldn't complete your booking. Please try again.", "danger")
                else:
                    notification_sent = send_confirmation(booking)
                    if notification_sent is False:
                        flash("Booking confirmed, but the email notification could not be sent.", "warning")
                    return redirect(url_for("booking_confirmation", booking_id=booking["booking_id"]))
        try:
            booked = get_booked_seats(movie_id, show_date)
        except (BotoCoreError, ClientError, sqlite3.Error):
            app.logger.exception("Could not load seat availability")
            flash("Seat availability is temporarily unavailable.", "danger")
            booked = set()
        return render_template(
            "seats.html", movie=movie, seats=SEATS, booked=booked, show_date=show_date
        )

    @app.get("/bookings/<booking_id>")
    @login_required
    def booking_confirmation(booking_id):
        booking = get_booking(booking_id)
        if not booking or booking["user_email"] != session["user_email"]:
            abort(404)
        return render_template("confirmation.html", booking=booking)

    @app.get("/history")
    @login_required
    def booking_history():
        try:
            bookings = get_user_bookings(session["user_email"])
        except (BotoCoreError, ClientError, sqlite3.Error):
            app.logger.exception("Could not load booking history")
            flash("Your booking history is temporarily unavailable.", "danger")
            bookings = []
        bookings.sort(key=lambda item: item["created_at"], reverse=True)
        return render_template("history.html", bookings=bookings)

    def local_db():
        connection = sqlite3.connect(app.config["DATABASE"])
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def database_connection():
        connection = local_db()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def init_db(flask_app):
        if flask_app.config["MOVIE_MAGIC_MODE"] == "aws":
            return
        database = Path(flask_app.config["DATABASE"])
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(database)) as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    email TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    password_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bookings (
                    booking_id TEXT PRIMARY KEY,
                    user_email TEXT NOT NULL,
                    movie_id TEXT NOT NULL,
                    movie_title TEXT NOT NULL,
                    show_date TEXT NOT NULL,
                    seats TEXT NOT NULL,
                    total REAL NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS booked_seats (
                    movie_id TEXT NOT NULL,
                    show_date TEXT NOT NULL,
                    seat TEXT NOT NULL,
                    booking_id TEXT NOT NULL,
                    PRIMARY KEY (movie_id, show_date, seat)
                );
                """
            )

    def save_user(email, name, password_hash):
        if app.config["MOVIE_MAGIC_MODE"] == "aws":
            app.extensions["dynamodb"].Table(app.config["USERS_TABLE"]).put_item(
                Item={"email": email, "name": name, "password_hash": password_hash},
                ConditionExpression="attribute_not_exists(email)",
            )
        else:
            with database_connection() as connection:
                connection.execute(
                    "INSERT INTO users (email, name, password_hash) VALUES (?, ?, ?)",
                    (email, name, password_hash),
                )

    def get_user(email):
        if app.config["MOVIE_MAGIC_MODE"] == "aws":
            response = app.extensions["dynamodb"].Table(app.config["USERS_TABLE"]).get_item(
                Key={"email": email}, ConsistentRead=True
            )
            return response.get("Item")
        with database_connection() as connection:
            row = connection.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            return dict(row) if row else None

    def create_booking(booking):
        if app.config["MOVIE_MAGIC_MODE"] == "aws":
            serializer = TypeSerializer()
            table = app.config["SEATS_TABLE"]
            actions = []
            for seat in booking["seats"]:
                actions.append({
                    "Put": {
                        "TableName": table,
                        "Item": {key: serializer.serialize(value) for key, value in {
                            "seat_key": f'{booking["movie_id"]}|{booking["show_date"]}|{seat}',
                            "movie_id": booking["movie_id"],
                            "show_date": booking["show_date"],
                            "seat": seat,
                            "booking_id": booking["booking_id"],
                        }.items()},
                        "ConditionExpression": "attribute_not_exists(seat_key)",
                    }
                })
            booking_item = dict(booking)
            booking_item["seats"] = ",".join(booking["seats"])
            booking_item["total"] = Decimal(str(booking["total"]))
            actions.append({
                "Put": {
                    "TableName": app.config["BOOKINGS_TABLE"],
                    "Item": {key: serializer.serialize(value) for key, value in booking_item.items()},
                    "ConditionExpression": "attribute_not_exists(booking_id)",
                }
            })
            try:
                app.extensions["dynamodb"].meta.client.transact_write_items(TransactItems=actions)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                    raise SeatUnavailable from error
                raise
            return
        with database_connection() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                for seat in booking["seats"]:
                    connection.execute(
                        "INSERT INTO booked_seats (movie_id, show_date, seat, booking_id) VALUES (?, ?, ?, ?)",
                        (booking["movie_id"], booking["show_date"], seat, booking["booking_id"]),
                    )
                connection.execute(
                    """INSERT INTO bookings
                    (booking_id, user_email, movie_id, movie_title, show_date, seats, total, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        booking["booking_id"], booking["user_email"], booking["movie_id"],
                        booking["movie_title"], booking["show_date"], ",".join(booking["seats"]),
                        booking["total"], booking["created_at"],
                    ),
                )
                connection.commit()
            except sqlite3.IntegrityError as error:
                connection.rollback()
                raise SeatUnavailable from error

    def get_booked_seats(movie_id, show_date):
        if app.config["MOVIE_MAGIC_MODE"] == "aws":
            table = app.extensions["dynamodb"].Table(app.config["SEATS_TABLE"])
            response = table.scan(
                FilterExpression="movie_id = :movie AND show_date = :day",
                ExpressionAttributeValues={":movie": movie_id, ":day": show_date},
                ProjectionExpression="seat",
            )
            booked = {item["seat"] for item in response.get("Items", [])}
            while response.get("LastEvaluatedKey"):
                response = table.scan(
                    FilterExpression="movie_id = :movie AND show_date = :day",
                    ExpressionAttributeValues={":movie": movie_id, ":day": show_date},
                    ProjectionExpression="seat",
                    ExclusiveStartKey=response["LastEvaluatedKey"],
                )
                booked.update(item["seat"] for item in response.get("Items", []))
            return booked
        with database_connection() as connection:
            rows = connection.execute(
                "SELECT seat FROM booked_seats WHERE movie_id = ? AND show_date = ?",
                (movie_id, show_date),
            ).fetchall()
            return {row["seat"] for row in rows}

    def get_booking(booking_id):
        if app.config["MOVIE_MAGIC_MODE"] == "aws":
            response = app.extensions["dynamodb"].Table(app.config["BOOKINGS_TABLE"]).get_item(
                Key={"booking_id": booking_id}, ConsistentRead=True
            )
            booking = response.get("Item")
            if booking:
                booking["seats"] = booking["seats"].split(",")
            return booking
        with database_connection() as connection:
            row = connection.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
            if not row:
                return None
            booking = dict(row)
            booking["seats"] = booking["seats"].split(",")
            return booking

    def get_user_bookings(email):
        if app.config["MOVIE_MAGIC_MODE"] == "aws":
            table = app.extensions["dynamodb"].Table(app.config["BOOKINGS_TABLE"])
            response = table.scan(FilterExpression="user_email = :email", ExpressionAttributeValues={":email": email})
            items = response.get("Items", [])
            while response.get("LastEvaluatedKey"):
                response = table.scan(
                    FilterExpression="user_email = :email",
                    ExpressionAttributeValues={":email": email},
                    ExclusiveStartKey=response["LastEvaluatedKey"],
                )
                items.extend(response.get("Items", []))
            for item in items:
                item["seats"] = item["seats"].split(",")
            return items
        with database_connection() as connection:
            rows = connection.execute(
                "SELECT * FROM bookings WHERE user_email = ? ORDER BY created_at DESC", (email,)
            ).fetchall()
            bookings = [dict(row) for row in rows]
            for booking in bookings:
                booking["seats"] = booking["seats"].split(",")
            return bookings

    def send_confirmation(booking):
        topic_arn = app.config.get("SNS_TOPIC_ARN")
        if app.config["MOVIE_MAGIC_MODE"] != "aws" or not topic_arn:
            return True
        try:
            app.extensions["sns"].publish(
                TopicArn=topic_arn,
                Subject="Your Movie Magic booking is confirmed",
                Message=(
                    f'Booking {booking["booking_id"]} confirmed for {booking["movie_title"]} '
                    f'on {booking["show_date"]}. Seats: {", ".join(booking["seats"])}. '
                    f'Total: ${booking["total"]:.2f}. Customer: {booking["user_email"]}.'
                ),
                MessageAttributes={
                    "email": {"DataType": "String", "StringValue": booking["user_email"]}
                },
            )
        except (BotoCoreError, ClientError):
            app.logger.exception("Booking succeeded, but SNS notification failed")
            return False
        return True

    def subscribe_confirmation_email(email):
        app.extensions["sns"].subscribe(
            TopicArn=app.config["SNS_TOPIC_ARN"],
            Protocol="email",
            Endpoint=email,
            Attributes={"FilterPolicy": json.dumps({"email": [email]})},
        )

    init_db(app)
    app.extensions["movie_magic_helpers"] = {
        "init_db": init_db,
        "get_booked_seats": get_booked_seats,
        "get_user": get_user,
        "get_user_bookings": get_user_bookings,
        "save_user": save_user,
        "create_booking": create_booking,
    }
    return app


class SeatUnavailable(Exception):
    pass


app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=True)
