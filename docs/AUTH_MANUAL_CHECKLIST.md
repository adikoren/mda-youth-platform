# Authentication: manual regression checklist (after the integrated release)

Run this on the staging-like test site or on production with a test account the owner controls. Do not use real
volunteer accounts. Do not create Google accounts for this checklist. Google sign-in was verified by hand before
this release; this list checks what changed since.

## A. Password sign-in and Remember Me
- [ ] Login screen: "זכור אותי" is checked by default.
- [ ] Sign in with it checked; close and reopen the browser: still signed in (cookie lasts about 30 days).
- [ ] Sign in with it unchecked; close the browser: signed out when it reopens.
- [ ] Sign in with a wrong password: the Hebrew message appears, nothing else changes.
- [ ] Log out: reusing the old cookie (DevTools, copy the `mda_session` value) returns a sign-in prompt.

## B. Google sign-in (already verified by hand; check the changes)
- [ ] Google sign-in for an existing, linked account: signs in directly, no new registration.
- [ ] Google sign-in with the address of an existing password account (not linked): the message says to sign in
      with the password and link Google from the profile. No registration screen appears.
- [ ] Profile, while signed in with the password: "link Google" works and asks for the password again first.
- [ ] Remember Me unchecked on the login screen, then Google sign-in: the session is short (signed out after about
      12 hours), and the Google link keeps the choice.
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

## E. Regression of older features
- [ ] Sign-up with email and password still goes to the pending screen.
- [ ] Mobile layout (phone width): the login screen fits without horizontal scrolling and the checkbox is easy to tap.
