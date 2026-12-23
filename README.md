# Wig shop WhatsApp bot

## 1. Drive
Make one folder of wig photos (JPG or PNG, under 5 MB). For each photo set the
description (right click > File information > Details):

    Name: Bone Straight 20 inch
    Price: 85000

or just name the file `Bone Straight 20 inch - 85000.jpg`.
Photos without a name and price are skipped.

## 2. Google access
In Google Cloud: create a project, enable the Drive API, create a service
account, download its JSON key as `service-account.json`, and share the folder
with the service account's email (Viewer).

## 3. WhatsApp
At developers.facebook.com create a Business app and add WhatsApp. Test with
Meta's test number first. To use her own number and keep the WhatsApp Business
app ("coexistence"), onboarding goes through Embedded Signup, usually via a
WhatsApp solution provider. A provider may use a different API address and
webhook format, so check its docs against `graph()` and `webhook()`.
Add a payment method, or service messages are not delivered.
Subscribe the webhook to `messages` and `smb_message_echoes`.

## 4. Run
    pip install -r requirements.txt
    cp .env.example .env    # fill it in
    dotenv run -- gunicorn -w 1 bot:app
Host it on any server with HTTPS; the webhook URL is https://your-host/webhook.
Keep one worker: chat pauses are held in memory and reset on restart.

## AI replies
Put a key from https://aistudio.google.com in `GEMINI_API_KEY`. Without it,
the bot uses its fixed rules.

## Facebook Page posts
In the same Meta app, get a long-lived **Page** access token for her Page with
`pages_manage_posts`, `pages_read_engagement` and `pages_show_list`. Fill in
`FB_PAGE_ID`, `FB_PAGE_TOKEN` and `SHOP_WHATSAPP` in `.env`.
Switch the app to **Live** before real posting, or the public may not see posts.

    dotenv run -- python bot.py preview   # see the next post, sends nothing
    dotenv run -- python bot.py post      # publish one new wig

To post daily at 10am, add this with `crontab -e` (check the server's timezone):

    0 10 * * * cd /path/to/wigbot && dotenv run -- python3 bot.py post >> post.log 2>&1

`posted.json` remembers what has gone out. Delete it to start over.
The test number cannot be used by ordinary customers, so set `SHOP_WHATSAPP`
to her real number once the bot is connected to it.

Never commit `.env` or `service-account.json`.
