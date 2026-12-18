---
name: search
description: Run the specified query in the Android app's search interface and leave the results visible.
---

# Search the app

- Identify the query and any expected match from the user's task details. If the query is missing or unclear, report blocked and say what the user needs to specify.
- Open the app's search interface and confirm the search field has focus. Clear an unrelated previous query. Enter the requested query exactly, using printable ASCII. Report blocked if the query contains unsupported characters or the literal sequence `%s`.
- If results update as you type, inspect them. If a submission is required, use the visible Search button or ENTER. Use the visible query and result state to distinguish results from suggestions and loading screens.
- Finish on the results screen once the query's outcome is visible. When the task specifies a particular match, show that match on screen before finishing. Report blocked if the app shows no such match, requires sign-in or opens an external app.
