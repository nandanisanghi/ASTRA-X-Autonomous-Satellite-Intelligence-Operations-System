# ASTRA-X mission control (Flutter)

A Flutter client for the ASTRA-X backend: live health, subsystem risk, AI root-cause
diagnoses, pending autonomous decisions with **approve / reject** (human-in-the-loop),
fault injection for demos and the twin calibration controls. It talks to the same
REST + WebSocket API as the web dashboard (`backend/main.py`).

The web dashboard (`frontend/`) remains the full 6-screen console; this app is the
operator's handheld / tablet console.

## Run

Requires the Flutter SDK (3.19+). The platform folders are not committed, so generate them once:

```
cd mobile
flutter create . --project-name astra_x_mission --platforms android,ios,windows,web
flutter pub get
flutter run            # pick a device
```

Start the backend so the phone can reach it (`python backend/main.py --host 0.0.0.0 --port 8000`)
and enter `http://<your-PC-IP>:8000` on the connect screen. Android emulators reach the host at
`http://10.0.2.2:8000`. For plain-HTTP access on Android add
`android:usesCleartextTraffic="true"` to the `<application>` tag of `android/app/src/main/AndroidManifest.xml`.

Status: written against the backend API, but not compiled in the development environment
(no Flutter SDK was available there). Run `flutter analyze` after `flutter pub get`.
