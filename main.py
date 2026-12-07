# app.py
import os
from flask import Flask, render_template_string

app = Flask(__name__)

CHANNEL = "sushidog"

# For local testing: localhost
# For production: set PARENT_DOMAIN=yourdomain.com
PARENT_DOMAIN = os.environ.get("PARENT_DOMAIN", "localhost")

PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Sushidog Live on Twitch</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 2rem; }
    iframe { max-width: 100%; border: 0; }
  </style>
</head>
<body>
  <h1>Sushidog Live on Twitch</h1>

  <iframe
    src="https://player.twitch.tv/?channel={{ channel }}&parent={{ parent }}"
    width="800"
    height="480"
    allowfullscreen
    allow="autoplay; fullscreen">
  </iframe>
</body>
</html>
"""

@app.route("/")
def index():
    return render_template_string(
        PAGE,
        channel=CHANNEL,
        parent=PARENT_DOMAIN
    )

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)