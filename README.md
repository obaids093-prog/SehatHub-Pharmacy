# SehatHub — Online Pharmacy Management System

SehatHub is a full-stack online pharmacy platform built as a DBMS semester project, modeled after real-world pharmaceutical services like Dawaai.pk and D.Watson. It covers the complete pharmacy workflow — from medicine catalog browsing, AI and pharmacist prescription verification, and cash-on-delivery ordering, to real-time inventory oversight and order dispatch tracking — across four dedicated user roles.

The application uses a 3-tier architecture with Python Flask, MySQL, and Tailwind CSS. It isolates database queries to the backend, enforces role-based access control across all routes, and uses Groq Vision to parse uploaded medical prescriptions.

[![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.x-000000?style=flat&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![MySQL](https://img.shields.io/badge/MySQL-8.0+-4479A1?style=flat&logo=mysql&logoColor=white)](https://www.mysql.com/)
[![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-3.x-38B2D8?style=flat&logo=tailwind-css&logoColor=white)](https://tailwindcss.com/)
[![Groq AI](https://img.shields.io/badge/Groq_Cloud-Vision_&_NLP-F55036?style=flat)](https://groq.com/)
[![React Native](https://img.shields.io/badge/React_Native-Expo_App-61DAFB?style=flat&logo=react&logoColor=black)](../sehathub-mobile/README.md)
[![YouTube Demo](https://img.shields.io/badge/YouTube-Watch%20Demo-FF0000?style=flat&logo=youtube&logoColor=white)](https://youtu.be/WUArUYThma8)

---

## Video Walkthrough

Watch the full system demo and feature walkthrough on YouTube:  
[![Watch SehatHub Demo Video](https://img.shields.io/badge/▶️%20Watch%20Demo%20Video-YouTube-red?style=for-the-badge&logo=youtube)](https://youtu.be/WUArUYThma8)  
Link: [https://youtu.be/WUArUYThma8](https://youtu.be/WUArUYThma8)


---

## Visual Preview

| Customer Catalog & Cart | Pharmacist Operations |
|---|---|
| ![Homescreen](images/homescreen.png) | ![Pharmacist Dashboard](images/pharmacist%20dashboard.png) |

| Admin Sales Analytics | AI Prescription Scanner |
|---|---|
| ![Admin Dashboard](images/admin%20dashboard.png) | ![AI Prescription Scanner](images/ai%20scanner.png) |

---

## Role Features

### Customer
- **Medicine Catalog:** Filter by category, brand, and price, with instant search.
- **Cart & Ordering:** Quantity adjustments, stock checks, and Cash on Delivery (COD) checkout.
- **Prescription Upload:** Upload doctor slips for pharmacist validation before order dispatch.
- **Order Tracking:** Five-stage timeline from `Placed` to `Delivered`.
- **Customer Reviews:** Star ratings and text feedback per medicine.
- **AI Health Assistant:** In-app clinical chatbot for dosage details, side effects, and precautions.

### Pharmacist
- **Prescription Queue:** Review prescription images with approve/reject actions.
- **Inventory Oversight:** Stock counters with low-stock warnings and category organization.
- **Fulfillment Panel:** Move confirmed orders into dispatch readiness.

### Admin
- **Sales Analytics:** Revenue trends, volume metrics, and top-selling products visualized with Chart.js.
- **User Governance:** Inspect registered accounts and toggle account status.
- **Catalog Management:** Add, edit, or archive medicines, brands, and categories.
- **Audit Logs:** Monitor sensitive administrative actions.

### Delivery Manager
- **Zone Dispatch:** Filter orders by assigned delivery territories.
- **Transit Updates:** Advance orders to `Out for Delivery` and `Delivered`.

---

## AI Utilities

1. **AI Prescription Scanner (`utils/ai_prescription.py`):** Uses Groq Cloud Vision models to extract medicine names, dosages, and instructions from uploaded images, while rejecting non-medical photos.
2. **AI Health Assistant (`utils/ai_chatbot.py`):** Uses Llama models via Groq to provide short, structured answers on medicine usages, contraindications, and platform navigation.

---

## Security Architecture

- **SQL Injection Defense:** All database queries in `routes/` use parameterized `%s` placeholders via `mysql-connector-python`.
- **Cross-Site Scripting (XSS):** Jinja2 template auto-escaping enabled on all output paths.
- **Cross-Site Request Forgery (CSRF):** Synchronizer tokens validated on state-changing POST requests via `utils/csrf.py`.
- **Password Security:** Salted Bcrypt hashes stored in MySQL; plain-text passwords are never saved.
- **Access Control:** Role decorators (`@customer_required`, `@pharmacist_required`, `@admin_required`, `@delivery_required`) guard each route.
- **Brute-Force Rate Limiting:** Login, signup, checkout, and AI endpoint throttling via `utils/rate_limit.py` and `utils/security.py`.
- **Email OTP & Fake-Domain Blocker:** Disposable email rejection, MX mail-server verification, and HMAC-SHA256 hashed 6-digit Email OTPs via `utils/email_otp.py`.
- **JWT Mobile Authentication:** Access & refresh tokens (`utils/jwt_auth.py`) with `expo-secure-store` on mobile, plus Pillow magic-byte upload inspection and OWASP HTTP security headers.
- **Session Protection:** Configured with `HttpOnly`, `SameSite=Lax`, and configurable `Secure` flags.

---

## Mobile App & Unified REST API (`/api/v1`)

SehatHub includes a cross-platform **React Native (Expo)** mobile application (`sehathub-mobile/`) connected to the same MySQL database through 35+ versioned JSON endpoints in `routes/api/`:
- **Customer & Guest Portals:** Guest browsing, OTP signup, 3D animated home showcase, category/brand filters, cart & atomic COD checkout, live 4-stage order tracking, AI Prescription Scanner, and AI Health Assistant.
- **Staff Portals:** Dedicated **Pharmacist Portal** (prescription queue, stock management), **Admin Console** (revenue charts, user management, catalog CRUD, sales reports, audit logs), and **Delivery Rider Portal**.
- **Documentation:** See [API_DOCUMENTATION.md](API_DOCUMENTATION.md) and [ARCHITECTURE_AND_SECURITY.md](ARCHITECTURE_AND_SECURITY.md).

---

## Architecture

SehatHub implements a 3-tier separation where client browsers interact exclusively with Flask application routes, and Flask manages all database transactions.

```
Presentation (HTML, Tailwind CSS, JS, Jinja2)
                      │
                      ▼
Application Logic (Python Flask Blueprints)
                      │
                      ▼
Data Persistence (MySQL / InnoDB Engine)
```

---

## Database Design

The schema contains 16+ normalized tables (Third Normal Form) with foreign-key constraints and ACID transaction handling during checkout.

![Entity Relationship Diagram](ER%20diagram.png)

Complete query examples (INNER JOIN, LEFT JOIN, RIGHT JOIN, and simulated FULL OUTER JOIN) are documented in [PROJECT_DOCUMENTATION.md](PROJECT_DOCUMENTATION.md).

---

## Project Structure

```
sehathub/
├── app.py                      # Flask application entry point & context processors
├── requirements.txt            # Python dependencies
├── sehathub_db.sql             # Complete database schema and seed data
├── ER diagram.png              # Entity-Relationship diagram
├── PROJECT_DOCUMENTATION.md    # Full academic and technical specification
├── API_DOCUMENTATION.md        # Versioned /api/v1 REST API reference
├── ARCHITECTURE_AND_SECURITY.md # Unified Web + Mobile & OWASP security guide
├── .env.example                # Template for environment variables
├── config/
│   └── database.py             # MySQL connection pool & Cloud SSL handler
├── routes/
│   ├── auth.py                 # Signup, login, Email OTP & password reset
│   ├── customer.py             # Catalog browsing, cart, checkout, tracking
│   ├── pharmacist.py           # Stock management and prescription verification
│   ├── admin.py                # Sales analytics and user administration
│   ├── delivery.py             # Delivery status dispatching
│   └── api/                    # Modular /api/v1 REST APIs for mobile app
├── utils/
│   ├── ai_prescription.py      # Groq Vision prescription extraction
│   ├── ai_chatbot.py           # Groq NLP health assistant
│   ├── auth_helpers.py         # Role-based route decorators
│   ├── csrf.py                 # CSRF generation and verification
│   ├── email_otp.py            # HMAC-SHA256 6-digit Email OTP service
│   ├── jwt_auth.py             # JWT access/refresh tokens & RBAC decorator
│   ├── rate_limit.py           # Login attempt throttling
│   ├── security.py             # OWASP headers, API rate limits, magic-byte upload check
│   └── validators.py           # Input, disposable-email & MX validation helpers
├── templates/                  # Jinja2 HTML templates organized by role
├── static/                     # CSS, JavaScript, and UI assets
├── images/                     # Interface screenshots
└── uploads/prescriptions/      # Secure storage for uploaded prescriptions
```

---

## Getting Started

### Prerequisites
- Python 3.10 or higher
- MySQL Server 8.0+ or MariaDB (e.g., via XAMPP)
- Optional: Groq Cloud API key for AI features

### Setup Instructions

1. **Clone the repository:**
   ```bash
   git clone https://github.com/obaids093-prog/SehatHub-Pharmacy.git
   cd SehatHub-Pharmacy
   ```

2. **Create and activate a virtual environment:**
   ```bash
   python -m venv venv
   # Windows:
   venv\Scripts\activate
   # Linux/macOS:
   source venv/bin/activate
   ```

3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment variables:**
   ```bash
   # Copy the example environment file
   copy .env.example .env     # Windows
   cp .env.example .env       # Linux/macOS
   ```
   Open `.env` and set your database credentials and secret key:
   ```env
   SECRET_KEY=your-random-secret-key
   DB_HOST=localhost
   DB_USER=root
   DB_PASSWORD=
   DB_NAME=sehathub_db
   GROQ_API_KEY=your_groq_api_key_optional
   ```

5. **Import the database schema:**
   - Start MySQL (e.g., in XAMPP control panel).
   - Create a database named `sehathub_db`.
   - Import `sehathub_db.sql` via phpMyAdmin or the MySQL CLI:
     ```bash
     mysql -u root -p sehathub_db < sehathub_db.sql
     ```

6. **Run the application:**
   ```bash
   python app.py
   ```
   Access the web interface at `http://127.0.0.1:5000`.

---

## Contributor

| Name | Roll No. | Role |
|---|---|---|
| **Syed Obaid Ali** | 9321 | Full-Stack Development & Database Architecture |

---

*Academic Project — Database Management Systems (DBMS)*
