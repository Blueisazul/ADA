# ADA Authentication & Authorization Boundary

## 1. Overview & Security Architecture

Phase 12.5 introduces a formal, transport-decoupled **Authentication and Authorization Boundary** for ADA.

Identity and permission checks take place BEFORE requests reach `ADAServiceRuntime` or ADA Core execution layers.

```text
                                CLIENT
                                   │
                                   ▼
                            TRANSPORT LAYER
                                   │
                                   ▼
                         AUTHENTICATION LAYER
                    (AuthenticationProvider / Principal)
                                   │
                                   ▼
                         AUTHORIZATION LAYER
                   (AuthorizationPolicy / Ownership)
                                   │
                                   ▼
                         SERVICE RUNTIME LAYER
                       (ADAServiceRuntime / Queue)
                                   │
                                   ▼
                                ADA CORE
```

---

## 2. Authentication Abstraction

- **`Principal`**: Immutable representation of identity containing `principal_id`, `auth_method`, and `metadata`. Does NOT store tokens, secrets, or passwords.
- **`AuthenticationProvider`**: Abstract interface for authenticating credentials.
- **`DevelopmentAuthenticationProvider`**: In-memory development provider using synthetic tokens (`dev-token-a`, `dev-token-b`, `dev-token-admin`). Never grants administrative privileges by default or via client body/header parameters.

---

## 3. Authorization Abstraction & Ownership

- **`Action`**: Explicit actions subject to policy evaluation (`REQUEST_CREATE`, `REQUEST_READ`, `REQUEST_EVENTS_READ`, `REQUEST_RESULT_READ`, `REQUEST_CANCEL`).
- **`Resource`**: Explicit targets (`request`, `events`, `result`).
- **`AuthorizationPolicy`**: Enforces resource ownership. Requests submitted by `user-a` record `owner_principal_id = "user-a"`. Attempts by `user-b` to access `user-a`'s requests are denied (`DENY`).

---

## 4. IDOR & Request Enumeration Protection

To prevent Insecure Direct Object Reference (IDOR) attacks and request ID enumeration:
- Unauthorized access attempts to another user's request return **`404 Not Found`** instead of `403 Forbidden`, concealing whether the request ID exists.

---

## 5. Audit & Redaction

- Authentication failures and authorization denials are logged via `AuditLog`.
- Credentials and tokens are automatically redacted as `[REDACTED]`.
