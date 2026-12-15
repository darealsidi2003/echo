# ECHO

A lightweight Python voice-matching prototype. No external Python packages or database are required.

## Run locally

```bash
python3 server.py
```

Open `http://localhost:8000`.

## Deploy on Render

1. Push the contents of this folder to a GitHub repository.
2. In Render, create a new **Blueprint** and select the repository.
3. Render reads `render.yaml` and creates the free web service.
4. Open the generated HTTPS URL.

Render provides the `PORT` environment variable. The server listens on `0.0.0.0` and uses that port.

## Important limitations

- No admin dashboard and no database are included.
- Sessions, matches, audio, reports, and temporary bans are held in server memory. They disappear when the service restarts or sleeps.
- This free deployment is a prototype, not a production-ready anonymous voice service. It has no durable moderation records, robust abuse prevention, verified age checks, or server-side audio duration inspection. Do not use it for sensitive information or rely on it as a safety-critical service.
- Browser location and microphone permissions require HTTPS in production. Render's generated URL uses HTTPS.
\n\nMatching update (v0.14): when either person skips, both are returned to the queue. A 3-second requeue cooldown makes the searching state visible and prevents immediate re-matching from masking it. After the cooldown, they can be matched again if no other eligible users are waiting.\n