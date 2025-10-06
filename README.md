# Oracle to Elasticsearch Mapping Suite

This application provides tooling to manage Oracle and Elasticsearch environments, build mappings, design dynamic search forms, and execute data synchronization workflows through a FastAPI web UI.

## Authentication

The UI is protected by session-based authentication. A default administrator account is created on first launch:

- **Username:** `admin`
- **Password:** value from the `DEFAULT_ADMIN_PASSWORD` environment variable (defaults to `admin123`).

Update the environment variable or change the password via the database before running in production environments. Administrators can create additional admin or read-only user accounts and assign saved forms to non-admin users through the **User Management** panel under the **UI Field Mapping Builder** tab.

## User Roles

- **Administrators** can access every feature, manage environments, create mappings/forms, and control user assignments.
- **Users** can access only the forms assigned to them. They see a streamlined view of the **UI Field Mapping Builder** tab listing their available forms.

## Running the App

Install dependencies and start the FastAPI application (example):

```bash
pip install -r requirements.txt
uvicorn main:app --reload
```

Set `SESSION_SECRET_KEY` and `DEFAULT_ADMIN_PASSWORD` in the environment to customize the session secret and default admin credentials.
