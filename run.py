import os
import logging

from lol import create_app, socketio

logging.basicConfig(level=logging.INFO)
logging.getLogger(__name__).info("Starting LOL application")
app = create_app()
logging.getLogger(__name__).info("LOL application initialized")


if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=int(os.environ.get(
        "PORT", "5000")), debug=os.environ.get("FLASK_DEBUG") == "1")
