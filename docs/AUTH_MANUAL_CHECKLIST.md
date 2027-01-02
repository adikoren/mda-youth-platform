# Authentication: manual regression checklist (after the integrated release)

Run this on the staging-like test site or on production with a test account the owner controls. Do not use real
volunteer accounts. Do not create Google accounts for this checklist. Google sign-in was verified by hand before
this release; this list checks what changed since.

## A. Password sign-in
- [ ] Sign in with a correct password: the home screen appears.
- [ ] Sign in with a wrong password: the Hebrew message appears and nothing else changes.
- [ ] Log out, then reuse the old session cookie (browser DevTools, the `mda_session` value): it no longer works.

## B. Google sign-in (already verified by hand; check the changes)
- [ ] Google sign-in for an existing, linked account: signs in directly, no new registration.
- [ ] Google sign-in with the address of an existing password account (not linked): the message says to sign in
      with the password and link Google from the profile. No registration screen appears.
- [ ] Profile, while signed in with the password: "link Google" works and asks for the password again first.
- [ ] New Google address: the weekday and phone screen appears; submitting it shows the "pending" screen.
- [ ] A second attempt with the same Google account before the first finished: the earlier screen stops working.
- [ ] Waiting more than 15 minutes on the weekday screen: the screen says the registration expired and asks to start
      again.

## C. Manager approval
- [ ] A manager sees the new applicant in the approval list for the chosen weekday.
- [ ] After approval, the applicant signs in with Google and reaches the home screen.
- [ ] The applicant cannot approve themselves.

## D. Password reset and Google-only accounts
- [ ] Forgot password for a password account: the email arrives from `notifications@youthrishon.com`, the link starts
      with `https://youthrishon.com/reset?token=`, and the link works once.
- [ ] Forgot password for a Google-only account: the same email arrives; the new password then signs in, and Google
      sign-in still works.
- [ ] After a successful reset: the other open sessions of that account stop working.
- [ ] A second use of the same link shows that it was already used.

## F. Switch to Google-only sign-in
- [ ] Sign in with Google using the address of an existing password account: the switch question appears, nothing
      has changed yet (the password still works in a second browser).
- [ ] Decline: back on the sign-in screen; the password still works; the Google account is not linked.
- [ ] Confirm: signed in; the password no longer works; another open browser session of the account stops working.
- [ ] After the switch, "שכחתי סיסמה" for that address sends nothing.
- [ ] Admin: from the user card, send the reset; the link works once and the password works again afterwards.
- [ ] A non-admin cannot send that reset.

## E. Regression of older features
- [ ] Sign-up with email and password still goes to the pending screen.
- [ ] Mobile layout (phone width): the login screen fits without horizontal scrolling and the checkbox is easy to tap.
