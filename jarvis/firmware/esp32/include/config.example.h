// Copy to include/config.h (git-ignored) and edit.
#pragma once

// --- Network -------------------------------------------------------------
#define WIFI_SSID   "your-wifi"
#define WIFI_PASS   "your-wifi-password"

// Where jarvisd runs. No trailing slash. http:// is fine on a trusted LAN or a
// Tailscale network; use https:// (reverse proxy / tunnel) over the internet.
#define JARVIS_URL    "http://192.168.1.50:8787"
// Output of:  python -m jarvisd token
#define JARVIS_TOKEN  "paste-your-token-here"
// For https:// URLs, either pin your server's root CA ...
// #define JARVIS_CA_CERT "-----BEGIN CERTIFICATE-----\n...\n-----END CERTIFICATE-----\n"
// ... or (less safe) skip verification and only encrypt:
// #define JARVIS_TLS_INSECURE

// --- Hardware (defaults suit an ESP32-S3 DevKitC-1) -----------------------
#define AUDIO_ENABLED  1      // 0 = serial-console only (bring-up without mic/speaker)
#define PIN_BUTTON     0      // push-to-talk, active LOW (GPIO0 = the BOOT button)
#define PIN_LED        -1     // simple LED, -1 = none (the S3 devkit RGB LED is addressable, not a plain GPIO)

// INMP441 I2S microphone (L/R pin tied to GND)
#define PIN_MIC_BCLK   4      // SCK
#define PIN_MIC_WS     5      // WS
#define PIN_MIC_DIN    6      // SD

// MAX98357A I2S amplifier
#define PIN_SPK_BCLK   15     // BCLK
#define PIN_SPK_LRC    16     // LRC
#define PIN_SPK_DIN    7      // DIN

#define MAX_RECORD_SECONDS  10
#define MIC_SHIFT           14   // 16 = unity gain for the INMP441; lower = louder
