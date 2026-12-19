# Daily owner report

* **Switch**: Automations > Daily owner report > *Send me the daily report* (saved immediately). Off means nothing is e-mailed or WhatsApped.
* **Recipient**: the e-mail the owner registered with (GymA registered as gyma@gmail.com gets it at gyma@gmail.com). The owner may choose another address in the same card. No platform-wide address can capture reports.
* **Sender**:
  * *Your own mailbox* (recommended): add SMTP host, username, app password and From address under *Report e-mail sender*. Reports are sent from your address through your provider. The password is stored encrypted.
  * *GymPilot relay* (default): sent through the platform `SMTP_*` settings, shown as "<Gym> via GymPilot", with Reply-To set to the owner. A relay cannot honestly send as `@gmail.com`, because SPF/DKIM would fail and the mail would land in spam.
* **WhatsApp summary**: optional, from the gym's own number, to the owner's number in the same card.
* Time: `REPORT_HOUR` (IST, default 21). History and delivery status appear under *Report history*.
