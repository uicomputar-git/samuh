# Samuh – Chit Fund Management (Flask + SQLite)

Samuh is a locally installable Flask application for managing chit-fund schemes, memberships, monthly installments, monthly auctions, bids, discount allocation, simulated payments and payout records.

**Payment transparency:** Payment and payout actions in this build are simulated for local testing only. They do not transfer money or connect to a live UPI/Razorpay account.

## Windows 10/11 setup

```bat
python -m venv venv
venv\\Scripts\\activate
pip install -r requirements.txt
python seed_data.py
python run.py
```

Open http://127.0.0.1:5000

## Login credentials

- Admin: `9999999999` / `Admin@123`
- Customers: `9876543210` through `9876543214` / `User@123`

## Scheme and installment rules

- Admin enters the **total scheme amount**, number of members and duration in months.
- Monthly installment is calculated automatically as `total scheme amount ÷ duration in months`.
- For this scheme model, total approved members must equal the duration in months.
- Example: ₹50,000 total scheme amount ÷ 5 months = ₹10,000 installment per member each month.
- There are no interest settings, interest credits or interest settlements in the application.

## Auction and bidding rules

- One auction is allowed per scheme per month.
- An auction can start only when all required scheme members have been approved.
- Minimum bid = `1% × total scheme amount × remaining scheme months`.
- Example for a ₹50,000 scheme over 5 months: month 1 minimum ₹2,500; month 2 ₹2,000; month 3 ₹1,500; month 4 ₹1,000; month 5 ₹500.
- There is **no maximum bid limit**.
- The highest valid bid wins. Ties are resolved by earliest bid submission.
- Customers can see the current highest bid amount and the highest bidder's name while the auction is open; the same winning bidder remains visible after close.
- Bid amount color coding is based on bid ÷ (total scheme amount × remaining months): green for 1%–5%, yellow for above 5% through 10%, red for above 10%. Values below 1% are neutral.
- The winning bid is divided equally among all approved members, including the winner, and applied only to that same month's installment. Unused discount does not carry forward.
- Installment payment opens after the monthly auction closes and the payment window ends 48 hours later.
- A member who has already won in a scheme cannot bid again in that scheme.

## Other features

- Mobile/password registration and login; password hashing and password change.
- Admin/customer dashboards, scheme activation and membership approval.
- Monthly installment generation, simulated payment recording and late-penalty calculation.
- Financial ledger, payout status and CSV payment report.
- Database-level uniqueness for memberships, monthly installments, bids and auction winners.

## Payment gateway status

The current payment flow records simulated transactions only. It does not initiate Razorpay live or sandbox charges. Implement server-side order creation, signature validation, webhook verification, idempotency and reconciliation before connecting payment credentials.

## Legal and production readiness

Chit businesses in India are regulated under applicable central/state chit fund laws and rules. Do not deploy this application, collect deposits, distribute real funds or process customer payments without qualified legal/compliance review, required registration/authorization, audited financial rules and secure payment-gateway implementation. Confirm applicable payout, commission and tax treatment before production use.

Before deployment, configure a strong `SECRET_KEY`, HTTPS, CSRF protection, backups, a production WSGI server, logging and a security review. This local prototype has not been certified for production financial use.

## Database upgrade note

`python run.py` performs non-destructive SQLite schema upgrades and preserves existing records. The new `total_scheme_amount` field is backfilled from the previous monthly installment multiplied by scheme duration. Back up `instance/chitfund.db` before upgrading. `python seed_data.py` drops and recreates the sample database; run it only when you intentionally want fresh sample data.


## Important when upgrading the bidding rules
Stop the currently running Flask process, replace the old Samuh project folder with this ZIP's `Samuh` folder, and start the app again using `python run.py`. Do not copy only the templates: `app.py` contains the server-side minimum-bid calculation. The page footer shows `bidding rules v3 (1% minimum)` so you can confirm the updated build is running. If the old 3% minimum is still shown, the browser/server is running an older project folder.


## Auction deadline and countdown
- Admin must set a bidding end date and time when opening each monthly auction.
- The Monthly Auctions page displays the scheduled end date/time and a live hours:minutes:seconds countdown (days are shown when more than 24 hours remain).
- New bids and bid updates are rejected by the server after the deadline, even if a customer leaves the page open.
- When the countdown reaches zero, the auction is marked as deadline passed; Admin should use Close Auction to finalize the highest valid bid and record the monthly payout/discount.
- Existing auctions created before this update have no scheduled end time; Admin must close those manually. New auctions require an end date/time in the future.


## Final-month no-bid settlement
- No auction or bidding is required in the final scheme month.
- The application checks approved members against the scheme's previous winning records.
- The only member who has not won in earlier months is recorded as the final winner.
- The final winner's payout is the full monthly pool (`monthly installment × total members`), with no bid deduction.
- The final winner and full payout appear in that customer's dashboard under My Winning Bids & Payouts. Admin can mark the payout settled using the normal payout workflow.
- The admin opens the final month through the existing Open Monthly Auction form, but no end date/time or bid is required for that final month. The app creates a closed final-settlement record instead of an auction.
- If the number of remaining non-winners is not exactly one, the application stops and asks Admin to review the previous winning records rather than guessing.

## Admin database backup and restore

Admins can open **Database Backup & Restore** from the left navigation.

- **Create Manual Backup** creates a consistent SQLite snapshot in the project's `backups/` folder.
- **Backup History** lists backup file names, creation date/time, and file size.
- **Download** downloads any listed backup.
- **Restore Selected Backup** accepts `.db`, `.sqlite`, or `.sqlite3` files. The app checks SQLite integrity and required Samuh tables before restoring.
- Before a restore, the currently active database is automatically backed up as a `samuh_pre_restore_*.db` file in `backups/`.

Keep the `backups/` folder outside the web server's public/static directory and copy important backups to another secure drive. During restore, ask users not to use the app. The restore feature is intended for a single-instance local deployment; for multi-worker production hosting, stop all application workers before restoring. Database backup files contain personal and financial records and must be protected accordingly.


### Strictly increasing bids
- Bids must be whole rupee amounts; decimal/paise values are not allowed.
- Every new bid must be at least ₹1 higher than the current highest valid bid.
- A member updating their own bid must increase it by at least ₹1 over their previous bid.
- Equal or lower bids and decimal/paise bids are rejected by the server, even if browser-side validation is bypassed.
- If the calculated minimum bid contains paise, it is rounded up to the next whole rupee.


## Administrator share and month-two settlement

- Each newly created scheme automatically reserves one approved share for the creating administrator. This share is included in `total_members` (Option A), not added on top.
- Example: 5 total shares = 1 administrator share + 4 customer shares.
- Month 2 has no customer bidding. The full pool (`monthly_installment * total_members`) is recorded as the administrator share payout and credited to the administrator's internal Samuh transaction ledger.
- The ledger is an internal accounting record only; it does not transfer money to a bank/UPI account. Admin should separately verify/record any external payment in payout management.
- Existing schemes created before this feature do not automatically gain an admin share. Before their month-two settlement, use scheme management to reserve one place within the existing capacity for the admin. If all places are already approved customer memberships, adjust membership capacity/status safely first; do not delete customer financial history.
- The month-two administrator share settlement takes precedence over the ordinary final-month auto-winner rule for a two-month scheme.
