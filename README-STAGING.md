# Like Dent: temporary lecturer staging demo

This is a **synthetic demonstration**, not a production medical service. Never enter real patient names, photos, contact details, or clinical information. The public server is protected by a separate HTTP Basic access gate; the application accounts inside it are also fake.

## What works and what does not

- The full HTML page and FastAPI API run together. Seeded fake patient and doctor accounts can log in and inspect bookings, calendar, messages, notifications, an image and a video reply. They can create more **fake** bookings and uploads during one running session.
- Registration and password reset are disabled on this online demo. Their end-to-end flows were checked locally; email delivery is not configured here.
- A free Render web service loses its SQLite database and uploads whenever it spins down, restarts, or redeploys. The startup script recreates the original synthetic dataset. Anything added during a session is temporary. This is unsuitable for real records and production.
- The fake app account password is in `README-FRIEND-MAC.md`. The separate HTTP Basic access gate must have a strong, distinct secret set in Render, never in Git or chat.

## Deploy after account access is available

1. In Render, create a **Blueprint** from this private GitHub repository and select `render.yaml`. Choose the Free plan shown by the Blueprint. Do not connect a real domain or add a paid disk. Keep Auto Deploy off.
2. Render will ask for `LIKEDENT_DEMO_GATE_USER` and `LIKEDENT_DEMO_GATE_PASSWORD`. Set a non-obvious user name and a strong unique password in Render's dashboard. Do not send either value in chat. Share them directly with the lecturer through your own trusted channel.
3. Wait for the deploy to finish. `/healthz` should return 200. Opening the service root should prompt for the separate access gate. After the gate, sign in using a fake app account from `README-FRIEND-MAC.md`.
4. Test guest navigation, patient and doctor sign-in, seeded booking/calendar/case/messages, a new fake booking, a fake upload, role separation, and phone layout on the deployed URL. Do not call the demo ready until those checks actually pass.

If the lecturer needs saved work to persist, email verification, or real users, stop here and move to durable database/file storage, email delivery, independent backups, and the full security/privacy review. Production deployment is a separate approval.
