#pragma once
// Run scripts/configure.py --firmware to create a gitignored config.h.
#define PEEKI_WIFI_SSID "MGuest"
#define PEEKI_WIFI_PASSWORD ""
#define PEEKI_SERVER_URL "https://peeki.tech"
#define PEEKI_DEVICE_TOKEN "REPLACE_WITH_PEEKI_DEVICE_TOKEN"
#define PEEKI_PORTAL_HOST "wifi-aruba.its.umich.edu"
#define PEEKI_PORTAL_PATH "/cgi-bin/login"
// Empty disables captive-portal authentication on ordinary Wi-Fi.
#define PEEKI_PORTAL_BODY ""
// PEM roots for the HTTPS endpoint. Never disable certificate verification for uploads.
#define PEEKI_CA_CERT ""
