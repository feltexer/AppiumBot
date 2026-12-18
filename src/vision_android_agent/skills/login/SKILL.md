---
name: login
description: Sign in through the Android app's own login form and stop once the signed-in screen is visible.
---

# Sign in

- Start from the current screen in the target app. If it already shows a signed-in session, finish without signing out or switching accounts.
- Find the app's sign-in form. Use `$SECRET_LOGIN` in the focused login field and `$SECRET_PASSWORD` in the focused password field. Submit once both fields are ready.
- Finish when a signed-in screen is visible, such as a dashboard with an account menu. Use the user's task details, when supplied, to identify that screen. A loading indicator or a closed keyboard alone is insufficient.
- Report blocked if the app asks for a one-time code or CAPTCHA, sends you to another app to authenticate, or rejects the credentials. Leave the screen where the user can take over.
