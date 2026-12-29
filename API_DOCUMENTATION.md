# SehatHub Mobile & Client REST API Reference (`/api/v1`)

Base URL (Local Wi-Fi): `http://<YOUR_LAPTOP_IP>:5001/api/v1`  
Authentication Header for protected routes:
```http
Authorization: Bearer <access_token>
```

---

## 1. System Health
- `GET /api/v1/health` — Checks server status and MySQL pool connectivity.

---

## 2. Authentication
| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `POST` | `/auth/signup` | Public | Register customer (`full_name`, `email`, `phone`, `password`). Blocks disposable/invalid-MX emails and sends a 6-digit Email OTP. |
| `POST` | `/auth/verify-otp` | Public | Verify 6-digit OTP (`email`, `otp`). Activates `email_verified=1` and returns JWT access + refresh tokens. |
| `POST` | `/auth/resend-otp` | Public | Resend 6-digit OTP (`email`, `purpose`: `'signup'` or `'reset'`). 60s cooldown enforced. |
| `POST` | `/auth/login` | Public | Login with `email` (or `username`) + `password`. Rate-limited (5 attempts / 15m). Returns `EMAIL_NOT_VERIFIED` if unverified. |
| `POST` | `/auth/forgot-password` | Public | Send 6-digit password reset OTP to `email` (generic response prevents email enumeration). |
| `POST` | `/auth/reset-password` | Public | Verify reset `otp` + `email` and set `new_password`. |
| `POST` | `/auth/refresh` | Public | Exchange `refresh_token` for a new `access_token`. |
| `GET` | `/auth/me` | Bearer | Returns authenticated user profile + customer address. |
| `PUT` | `/auth/profile` | Bearer | Update `full_name`, `phone`, `address`, `city`. |
| `POST` | `/auth/change-password` | Bearer | Verify `current_password` and update to `new_password`. |

---

## 3. Catalog & Medicines
| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `GET` | `/home` | Public | Returns categories, featured medicines, and top brands for Mobile Home screen. |
| `GET` | `/categories` | Public | Lists all categories with active medicine counts. |
| `GET` | `/medicines` | Public | Search & filter (`?search=`, `?category_id=`, `?brand_id=`, `?type=OTC|Prescription`, `?page=1&limit=20`). |
| `GET` | `/medicines/<id>` | Public | Full medicine info, all pack variants (`variant_id`, `pack_size`, `price`, `stock_qty`), and reviews. |
| `POST` | `/medicines/<id>/reviews` | Customer | Submit `{ "rating": 1..5, "comment": "..." }`. |

---

## 4. Cart, Checkout & Orders (Customer)
| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `GET` | `/cart` | Customer | Get cart items, subtotal, delivery fee, and `requires_prescription` flag. |
| `POST` | `/cart/add` | Customer | Body: `{ "variant_id": 1, "quantity": 1 }`. Validates stock before adding. |
| `PUT` | `/cart/update` | Customer | Body: `{ "cart_item_id": 1, "quantity": 2 }` (`0` removes item). |
| `DELETE` | `/cart/remove/<cart_item_id>` | Customer | Remove specific cart item. |
| `POST` | `/checkout` | Customer | Atomic transaction checkout. Body: `{ "full_name", "phone", "address_line", "city", "payment_method", "special_instructions" }`. |
| `GET` | `/orders` | Customer | Customer's order history list. |
| `GET` | `/orders/<order_id>` | Customer | Detailed order breakdown and line items (IDOR-protected). |
| `POST` | `/orders/<order_id>/cancel` | Customer | Cancels `placed`/`confirmed` orders and restores stock atomically. |

---

## 5. Prescriptions & Notifications
| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `GET` | `/prescriptions` | Customer | List uploaded prescriptions and pharmacist review status. |
| `POST` | `/prescriptions/upload` | Customer | Multipart form (`prescription_file` JPG/PNG/WEBP/PDF, max 5MB). |
| `GET` | `/notifications` | Bearer | Fetch latest 30 notifications and `unread_count`. |
| `POST` | `/notifications/read` | Bearer | Mark all notifications as read. |

---

## 6. AI Features
| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `POST` | `/ai/scan-prescription` | Bearer | Multipart form (`prescription` JPG/PNG/WEBP). Returns Groq Vision JSON analysis (`medicines`, `clinical_notes`, `is_prescription`). |
| `POST` | `/ai/chat` | Bearer | Body: `{ "message": "...", "history": [] }`. Clinical AI Health Assistant reply. |

---

## 7. Staff Endpoints (Pharmacist, Admin & Delivery Portals)
- **Pharmacist (`role = pharmacist`):**
  - `GET /pharmacist/dashboard`
  - `GET /pharmacist/prescriptions?status=all|pending|approved|rejected`
  - `POST /pharmacist/prescriptions/<id>/verify` (`{ "decision": "approved" | "rejected", "reason": "..." }`)
  - `GET /pharmacist/inventory?search=&page=1`
  - `POST /pharmacist/inventory/<variant_id>/stock` (`{ "stock_qty": 25 }`)
- **Admin (`role = admin`):**
  - `GET /admin/dashboard`
  - `GET /admin/users?role=all|customer|pharmacist|delivery|admin&search=`
  - `POST /admin/users/create` (`{ "full_name", "email", "phone", "password", "role" }`)
  - `POST /admin/users/<id>/toggle`
  - `POST /admin/users/<id>/reset-password`
  - `GET /admin/medicines` & `POST /admin/medicines` & `POST /admin/medicines/<id>/toggle` *(also accessible to `pharmacist`)*
  - `GET /admin/reports`
  - `GET /admin/audit-logs?action=`
- **Delivery Manager (`role = delivery`):**
  - `GET /delivery/dashboard`
  - `POST /delivery/orders/<id>/advance` (`packed -> shipped -> delivered`)
