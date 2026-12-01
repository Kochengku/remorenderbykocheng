import os
# config.py
# Konfigurasi api send email
EMAIL_API_TOKEN = os.getenv("RESEND_API_KEY", "")

# Konfigurasi google Login
G_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
G_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")

# Konfigurasi admin website
admin_mail = 'kentukimeme@gmail.com' #ganti dengan email admin
moderator_mail = 'amin@gmail.com'

# Konfigurasi link
ouolink = 'https://ouo.io/7fQjGb'
telegrambotlink = 'http://t.me/kochengs_bot'
whatsapp_number = '6281775155057'
whatsapp_channel = 'https://whatsapp.com/channel/0029Vb2IjRwFi8xZpEVes12h'
telegram_user = 'Dodolzzzz'
telegram_channel = 'https://t.me/freepanelptro'

# Konfigurasi email notifikasi
ZEPTO_API_URL = "https://api.zeptomail.com/v1.1/email"
ZEPTO_API_KEY = "Zoho-enczapikey wSsVR61//h75DawrzTatcuYxy1xUVVmiFxh93gGg73GtTarGosc9wUzNA1XyGPYXRTJvEzRGob19nUgA0WUPiNUvnFoBDCiF9mqRe1U4J3x17qnvhDzPW2hUmheMKIgAwg5qnWVlFMgh+g=="
FROM_EMAIL = "warning@kocheng.biz.id"
FROM_NAME = "Kochengs Hosting"