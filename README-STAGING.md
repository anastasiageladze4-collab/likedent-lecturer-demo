# Like Dent: temporary lecturer staging demo

This is a **synthetic demonstration**, not a production medical service. Never enter real patient names, photos, contact details, or clinical information. The public server is protected by a separate HTTP Basic access gate; the application accounts inside it are also fake.

## What works and what does not

- The full HTML page and FastAPI API run together. Seeded fake patient and doctor accounts can log in and inspect bookings, calendar, messages, notifications, an image and a video reply. They can create more **fake** bookings and uploads during one running session.
- Registration and password reset are disabled on this online demo. Their end-to-end flows were checked locally; email delivery is not configured here.
- With `LIKEDENT_DATABASE_URL` set (Supabase), accounts, bookings, cases and messages are **kept** across restarts. Without it, a free Render service uses a temporary SQLite file that is wiped on every spin-down, restart or redeploy.
- Uploaded photos/videos are still stored on Render's temporary disk and are lost on restart. The startup script re-creates the seeded demo case's photo and video each time; other uploads show as "no longer available". This is unsuitable for real records and production.
- The fake app account password is in `README-FRIEND-MAC.md`. The separate HTTP Basic access gate must have a strong, distinct secret set in Render, never in Git or chat.

**Access gate is optional.** Leave both `LIKEDENT_DEMO_GATE_USER` and `LIKEDENT_DEMO_GATE_PASSWORD` unset to open the demo without the browser login prompt (anyone with the URL can then use the fake accounts). Set both to turn the gate back on.

## Deploy after account access is available

1. In Render, create a **Blueprint** from this private GitHub repository and select `render.yaml`. Choose the Free plan shown by the Blueprint. Do not connect a real domain or add a paid disk. Keep Auto Deploy off.
2. Render will ask for `LIKEDENT_DATABASE_URL`, `LIKEDENT_DEMO_GATE_USER` and `LIKEDENT_DEMO_GATE_PASSWORD`. For `LIKEDENT_DATABASE_URL` use the Supabase **Session pooler** URI (Supabase → Connect → Session pooler, port 5432, with the database password filled in). The *direct* connection does not work from Render because it is IPv6-only. The tables are created automatically, and fake accounts are added only if the database is empty. For the gate values, set a non-obvious user name and a strong unique password in Render's dashboard. Do not send either value in chat. Share them directly with the lecturer through your own trusted channel.
3. Wait for the deploy to finish. `/healthz` should return 200. Opening the service root should prompt for the separate access gate. After the gate, sign in using a fake app account from `README-FRIEND-MAC.md`.
4. Test guest navigation, patient and doctor sign-in, seeded booking/calendar/case/messages, a new fake booking, a fake upload, role separation, and phone layout on the deployed URL. Do not call the demo ready until those checks actually pass.

If the lecturer needs saved work to persist, email verification, or real users, stop here and move to durable database/file storage, email delivery, independent backups, and the full security/privacy review. Production deployment is a separate approval.
