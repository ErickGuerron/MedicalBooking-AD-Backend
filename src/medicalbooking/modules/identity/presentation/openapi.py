"""OpenAPI fragment for the administrator contract: sign in, current user, create users.

Request schemas are generated from the same Pydantic models that validate requests, so
the published contract cannot drift from the implementation.
"""

from __future__ import annotations

from typing import Any

from medicalbooking.modules.identity.presentation.routes import (
    CreateUserRequest,
    LoginRequest,
    RegisterRequest,
    UpdateUserRequest,
    UserStatusRequest,
)

_PROBLEM_CONTENT = {
    "application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}
}
_BEARER = [{"bearerAuth": []}]


def _json_body(schema_name: str) -> dict[str, Any]:
    return {
        "required": True,
        "content": {
            "application/json": {"schema": {"$ref": f"#/components/schemas/{schema_name}"}}
        },
    }


def _json_response(description: str, schema_name: str) -> dict[str, Any]:
    return {
        "description": description,
        "content": {
            "application/json": {"schema": {"$ref": f"#/components/schemas/{schema_name}"}}
        },
    }


def _problem(description: str) -> dict[str, Any]:
    return {"description": description, "content": _PROBLEM_CONTENT}


def identity_fragment() -> dict[str, Any]:
    return {
        "paths": {
            "/api/v1/auth/login": {
                "post": {
                    "tags": ["Identity"],
                    "operationId": "login",
                    "summary": "Sign in with email and password",
                    "description": (
                        "Returns a short-lived bearer token. Unknown emails and wrong "
                        "passwords return the same problem."
                    ),
                    "requestBody": _json_body("LoginRequest"),
                    "responses": {
                        "200": _json_response("Token issued", "LoginResponse"),
                        "401": _problem("Invalid credentials"),
                        "422": _problem("Invalid request body"),
                    },
                }
            },
            "/api/v1/me/password": {
                "post": {
                    "tags": ["Identity"],
                    "operationId": "changeOwnPassword",
                    "summary": "Change the signed-in account's password",
                    "description": (
                        "Proves the current password first. A wrong current password is 403, "
                        "never 401, so the session is kept. The new password must differ and have "
                        "at least 12 characters. A wrong current password is a failed sign-in."
                    ),
                    "security": _BEARER,
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["current_password", "new_password"],
                                    "properties": {
                                        "current_password": {
                                            "type": "string",
                                            "minLength": 1,
                                        },
                                        "new_password": {
                                            "type": "string",
                                            "minLength": 12,
                                            "maxLength": 256,
                                        },
                                    },
                                }
                            }
                        },
                    },
                    "responses": {
                        "204": {"description": "Password changed"},
                        "401": _problem("Missing, malformed or inactive credentials"),
                        "403": _problem("The current password is not correct"),
                        "422": _problem("New password too short, or equal to the current one"),
                    },
                }
            },
            "/api/v1/me": {
                "get": {
                    "tags": ["Identity"],
                    "operationId": "getCurrentUser",
                    "summary": "Read the authenticated user, roles and permissions",
                    "security": _BEARER,
                    "responses": {
                        "200": _json_response("Authenticated user", "MeResponse"),
                        "401": _problem("Missing, malformed or inactive credentials"),
                    },
                }
            },
            "/api/v1/users": {
                "get": {
                    "tags": ["Identity"],
                    "operationId": "listUsers",
                    "summary": "List user accounts (administrator)",
                    "description": (
                        "Requires the usuarios.administrar permission. Ordered by email. Never "
                        "carries credentials."
                    ),
                    "security": _BEARER,
                    "parameters": [
                        {
                            "name": "limit",
                            "in": "query",
                            "required": False,
                            "schema": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 200,
                                "default": 50,
                            },
                        },
                        {
                            "name": "offset",
                            "in": "query",
                            "required": False,
                            "schema": {
                                "type": "integer",
                                "minimum": 0,
                                "maximum": 2147483647,
                                "default": 0,
                            },
                        },
                    ],
                    "responses": {
                        "200": _json_response("Users", "UserList"),
                        "401": _problem("Missing, malformed or inactive credentials"),
                        "403": _problem("Caller lacks usuarios.administrar"),
                        "422": _problem("Invalid limit or offset"),
                    },
                },
                "post": {
                    "tags": ["Identity"],
                    "operationId": "createUser",
                    "summary": "Create a user account (administrator)",
                    "description": "Requires the usuarios.administrar permission.",
                    "security": _BEARER,
                    "requestBody": _json_body("CreateUserRequest"),
                    "responses": {
                        "201": _json_response("User created", "UserCreated"),
                        "401": _problem("Missing, malformed or inactive credentials"),
                        "403": _problem("Caller lacks usuarios.administrar"),
                        "409": _problem("Email already registered"),
                        "422": _problem("Invalid request body"),
                    },
                },
            },
            "/api/v1/users/{user_id}": {
                "put": {
                    "tags": ["Identity"],
                    "operationId": "updateUser",
                    "summary": "Edit account names, email and roles (administrator)",
                    "security": _BEARER,
                    "parameters": [
                        {
                            "name": "user_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "format": "uuid"},
                        }
                    ],
                    "requestBody": _json_body("UpdateUserRequest"),
                    "responses": {
                        "200": _json_response("Updated account", "UserSummary"),
                        "401": _problem("Authentication required"),
                        "403": _problem("Administrator required"),
                        "404": _problem("User not found"),
                        "409": _problem("Duplicate email/registration or own admin role removal"),
                        "422": _problem("Invalid fields"),
                    },
                }
            },
            "/api/v1/users/{user_id}/status": {
                "patch": {
                    "tags": ["Identity"],
                    "operationId": "setUserActive",
                    "summary": "Activate or logically deactivate an account (administrator)",
                    "security": _BEARER,
                    "parameters": [
                        {
                            "name": "user_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "format": "uuid"},
                        }
                    ],
                    "requestBody": _json_body("UserStatusRequest"),
                    "responses": {
                        "200": _json_response("Account status", "UserSummary"),
                        "401": _problem("Authentication required"),
                        "403": _problem("Administrator required"),
                        "404": _problem("User not found"),
                        "409": _problem("Cannot deactivate own account"),
                        "422": _problem("Invalid fields"),
                    },
                }
            },
            "/api/v1/auth/register": {
                "post": {
                    "tags": ["Identity"],
                    "operationId": "registerPatient",
                    "summary": "Register as a patient (public, email verification)",
                    "description": (
                        "Always answers 202 with the same message, whether or not the email "
                        "already has an account. The account stays inactive until the link "
                        "sent by email is opened. sexo (M or F) and fecha_nacimiento "
                        "(YYYY-MM-DD) are "
                        "optional and stored on the patient record."
                    ),
                    "requestBody": _json_body("RegisterRequest"),
                    "responses": {
                        "202": _json_response("Request accepted", "RegistrationAccepted"),
                        "409": _problem("The identity document is already registered"),
                        "422": _problem("Invalid request body, weak password or document"),
                    },
                }
            },
            "/api/v1/auth/verify-email": {
                "get": {
                    "tags": ["Identity"],
                    "operationId": "verifyEmail",
                    "summary": "Activate an account from the email link",
                    "description": "The token is single use and expires after 24 hours.",
                    "parameters": [
                        {
                            "name": "token",
                            "in": "query",
                            "required": True,
                            "schema": {"type": "string", "maxLength": 200},
                        }
                    ],
                    "responses": {
                        "200": _json_response("Account activated", "EmailVerified"),
                        "422": _problem("Link invalid, already used, or expired"),
                    },
                }
            },
        },
        "components": {
            "schemas": {
                "LoginRequest": LoginRequest.model_json_schema(),
                "CreateUserRequest": CreateUserRequest.model_json_schema(),
                "UpdateUserRequest": UpdateUserRequest.model_json_schema(),
                "UserStatusRequest": UserStatusRequest.model_json_schema(),
                "RegisterRequest": RegisterRequest.model_json_schema(),
                "RegistrationAccepted": {
                    "type": "object",
                    "required": ["message"],
                    "properties": {"message": {"type": "string"}},
                },
                "EmailVerified": {
                    "type": "object",
                    "required": ["verified"],
                    "properties": {"verified": {"type": "boolean", "const": True}},
                },
                "LoginResponse": {
                    "type": "object",
                    "required": ["access_token", "token_type", "expires_in"],
                    "properties": {
                        "access_token": {"type": "string"},
                        "token_type": {"type": "string", "const": "Bearer"},
                        "expires_in": {"type": "integer", "description": "Seconds"},
                    },
                },
                "MeResponse": {
                    "type": "object",
                    "required": [
                        "id",
                        "roles",
                        "permissions",
                        "nombre",
                        "apellido",
                        "correo",
                    ],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "roles": {"type": "array", "items": {"type": "string"}},
                        "permissions": {"type": "array", "items": {"type": "string"}},
                        "nombre": {"type": "string"},
                        "apellido": {"type": "string"},
                        "correo": {"type": "string", "format": "email"},
                    },
                },
                "UserCreated": {
                    "type": "object",
                    "required": ["id"],
                    "properties": {"id": {"type": "string", "format": "uuid"}},
                },
                "UserSummary": {
                    "type": "object",
                    "required": [
                        "id",
                        "email",
                        "nombres",
                        "apellidos",
                        "activo",
                        "roles",
                    ],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "email": {"type": "string"},
                        "nombres": {"type": "string"},
                        "apellidos": {"type": "string"},
                        "activo": {"type": "boolean"},
                        "roles": {"type": "array", "items": {"type": "string"}},
                    },
                },
                "UserList": {
                    "type": "object",
                    "required": ["items"],
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/UserSummary"},
                        }
                    },
                },
            }
        },
    }
