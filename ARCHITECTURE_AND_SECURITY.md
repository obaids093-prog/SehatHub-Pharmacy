# SehatHub — Industrial Architecture, Database & OWASP Security Guide

This document explains how the SehatHub backend is structured for both the **Web Portal** and the **React Native Mobile App**, how database stability is guaranteed, and how OWASP security controls are implemented.

---

## 1. Unified Backend Architecture (Web + Mobile App)

Both clients talk to one Flask backend and one normalized MySQL database:

```text
  [ Web Browser (Jinja2) ]           [ React Native App (Expo) ]
             │                                    │
             │ Session Cookie + CSRF              │ JWT Bearer Token + CORS
             ▼                                    ▼
  ┌──────────────────────────────────────────────────────────────┐
  │                  Flask Application (app.py)                  │
  │  • Web Blueprints: /auth, /customer, /pharmacist, /admin     │
  │  • Mobile REST API: /api/v1/* (routes/api/)                  │
  └──────────────────────────────┬───────────────────────────────┘
                                 │
                                 ▼
               [ MySQL Connection Pool (config/database.py) ]
                                 │
                                 ▼
                 [ MySQL 8.0 / Cloud Managed MySQL (InnoDB) ]
```

### Why This Architecture Doesn't Crash Under Load
1. **Connection Pooling (`config/database.py`):** Uses `MySQLConnectionPool` (default pool size `10`, configurable via `DB_POOL_SIZE`) with automatic `ping(reconnect=True)` before handing out connections. Prevents `"Too many connections"` and `"MySQL server has gone away"` crashes.
2. **Atomic Checkout (`routes/api/customer.py`):** Uses `SELECT ... FOR UPDATE` inside a single InnoDB transaction so simultaneous web + mobile orders cannot oversell stock.
3. **Modular API Package (`routes/api/`):** Split cleanly by domain:
   - `routes/api/__init__.py` — Blueprint setup, health probe (`/api/v1/health`), Decimal/datetime JSON serialization.
   - `routes/api/auth.py` — Signup, Login, Refresh Token, Profile, Password Change.
   - `routes/api/catalog.py` — Home feed, Categories, Paginated Search, Product Detail, Reviews.
   - `routes/api/customer.py` — Cart, Checkout, Order Tracking, Order Cancel, Prescriptions, Notifications.
   - `routes/api/ai.py` — Groq Vision Prescription Scanner & Clinical Chatbot.
   - `routes/api/staff.py` — Pharmacist, Admin, and Delivery Manager mobile endpoints.

---

## 2. Database Choice & Moving Off Localhost (Zero-Crash Setup)

### Why MySQL (InnoDB) Is Best Here
- Pharmacy inventory, prescriptions, and orders require strict **ACID transactions** and foreign-key integrity (`users → customers → orders → order_items → medicine_variants`).
- Your existing 17-table schema (`sehathub_db.sql`) is already normalized to **3NF**.

### How to Move from Local XAMPP to Free 24/7 Cloud MySQL
When you want the app to work anywhere (4G/college Wi-Fi) without keeping XAMPP open:
1. Create a free MySQL-compatible cluster on **TiDB Cloud Serverless** or **Aiven for MySQL**.
2. Import `sehathub_db.sql` using MySQL Workbench, DBeaver, or `mysql` CLI.
3. Update `.env`:
   ```env
   DB_HOST=your-cloud-host.tidbcloud.com
   DB_PORT=4000
   DB_USER=your-user
   DB_PASSWORD=your-password
   DB_NAME=sehathub_db
   DB_SSL_MODE=REQUIRED
   ```
No Python code changes are required because `config/database.py` already reads `DB_PORT` and `DB_SSL_MODE` / `DB_SSL_CA`.

---

## 3. OWASP Security Implementation Matrix

| OWASP Risk | Control Implemented | File(s) |
|---|---|---|
| **A01: Broken Access Control** | Role-based decorators (`@role_required` for web, `@jwt_required(role)` for mobile), strict IDOR ownership filters (`WHERE customer_id = %s`), deactivated user rejection on every API call. | `utils/auth_helpers.py`, `utils/jwt_auth.py`, `routes/api/` |
| **A02: Cryptographic Failures** | Salted `bcrypt` password hashing, HS256 JWT Access Tokens (2h expiry) + Refresh Tokens (14d expiry), `expo-secure-store` hardware-backed encrypted storage on mobile, strong runtime secret fallback. | `utils/jwt_auth.py`, `routes/auth.py`, `app.py` |
| **A03: Injection** | 100% parameterized SQL queries (`%s` placeholders) across all web and mobile routes; strict field & regex validation. | `routes/api/*.py`, `utils/validators.py` |
| **A04: Insecure Design** | Sliding-window API rate limiters (`api_rate_limit`) on signup, login, refresh, checkout, and AI endpoints; Pillow magic-byte image inspection (`validate_image_upload`) blocking disguised executables. | `utils/security.py`, `utils/rate_limit.py` |
| **A05: Security Misconfiguration** | OWASP HTTP response headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy`, `Permissions-Policy`, `Content-Security-Policy`, `Cache-Control: no-store`), scoped CORS on `/api/v1/*`, 5MB `MAX_CONTENT_LENGTH`. | `utils/security.py`, `app.py` |
| **A07: Authentication Failures** | Brute-force IP lockout (`5` failed attempts → 15 min cooldown), generic login error messages (prevents email enumeration), password complexity enforcement, disposable/MX email verification, and HMAC-SHA256 hashed 6-digit Email OTPs (5-min expiry, 5-attempt cap). | `routes/api/auth.py`, `utils/email_otp.py`, `utils/rate_limit.py`, `utils/validators.py` |
| **A09: Logging & Auditability** | Sensitive staff actions (`PRESCRIPTION_APPROVED`, `USER_STATUS_TOGGLE`, `STOCK_UPDATE`) logged in `audit_logs`. | `utils/audit.py`, `routes/api/staff.py` |
