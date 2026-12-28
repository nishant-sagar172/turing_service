# Turing console

The Next.js console our own team uses to manage clients, agents, phone numbers, campaigns and calls.

## Run

```bash
npm install
cp .env.local.example .env.local   # then fill in the values below
npm run dev                        # http://localhost:3001
```

The backend must be running too (see the main README).

| Variable | Purpose |
|---|---|
| `TURING_API_URL` | Backend address, `http://localhost:8005` by default |
| `TURING_ADMIN_KEY` | The backend's `ADMIN_API_KEY`. Unset turns the console's data off (404) |
| `OPERATOR_PASSWORD` | Shared console password. Unset turns sign-in off (503) |
| `OPERATOR_SESSION_SECRET` | Long random string that signs the session cookie. Unset turns sign-in off (503) |

## Sign-in

`/api/login` sets a signed cookie for 12 hours. After 5 wrong passwords from one address, sign-in from it is
refused for 15 minutes. `middleware.ts` only redirects to `/login`; the real check is in
`app/proxy/admin/[...path]/route.ts`, which verifies the cookie before adding the admin key.

## Pages

| Route | Purpose |
|---|---|
| `/` | Service and Bolna status |
| `/clients`, `/clients/[id]` | Approve clients; set their keys, settings, agents and numbers |
| `/agents`, `/phone-numbers` | What Bolna has, with a sync button |
| `/calls` | Call records and single test calls |
| `/batches`, `/batches/[id]` | Campaigns and their calls |
| `/analytics` | Call and outcome figures |
