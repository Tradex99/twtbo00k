const DEFAULT_CHANNEL = "qring99";
const CHANNEL_RE = /^[a-zA-Z0-9_]{1,25}$/;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const parent = url.hostname;

    let channel = DEFAULT_CHANNEL;
    if (env.TWITCH_KV) {
      const stored = await env.TWITCH_KV.get("channel");
      if (stored && CHANNEL_RE.test(stored)) channel = stored;
    }

    const override = url.searchParams.get("channel");
    if (override && CHANNEL_RE.test(override)) channel = override;

    const html = `<!DOCTYPE html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Live Twitch Stream</title>
  <style>
    body {
      margin: 0;
      background: #111;
      display: flex;
      justify-content: center;
      align-items: center;
      min-height: 100vh;
    }
    iframe {
      width: 100%;
      max-width: 1000px;
      aspect-ratio: 16 / 9;
      border: 0;
    }
  </style>
</head>
<body>
  <iframe
    src="https://player.twitch.tv/?channel=${channel}&parent=${parent}&autoplay=true&muted=true"
    allow="autoplay; fullscreen; encrypted-media"
    allowfullscreen>
  </iframe>
</body>
</html>`;

    return new Response(html, {
      headers: {
        "Content-Type": "text/html;charset=UTF-8"
      }
    });
  }
};
