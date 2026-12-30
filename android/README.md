# OPERATION employee Android app

Native Kotlin app with two screens: Employee ID/PIN login and the ON DUTY home
screen. Starting duty requires an explicit in-app consent and Android location
permission. A location foreground service runs only while on duty and shows a
persistent notification with a stop action.

The login screen fades in with the OPERATION mark. The duty status dot uses a
slow pulse/ripple while on duty and a smooth status-color transition; the home
screen also shows battery, network, GPS, and last-location cards. Haptics are
limited to duty/overlay actions, and the ripple animation is not run while off
duty.

The service samples location and device/network state every 30 seconds. When
the API is unreachable, location samples are stored in the private Room
database and retried oldest-first when connectivity returns. The login token
is encrypted using an Android Keystore AES-GCM key. A floating status dot is
optional and requires the user to grant Android's overlay special access.

## Backend contract

Set the API base URL to an HTTPS URL ending in `/`. For example, from the
`android` directory:

```bash
export OPERATION_API_BASE_URL="https://your-api.example/"
```

`POST /api/login` accepts:

```json
{"employee_id": "EMP001", "pin": "employee-pin"}
```

It must return a successful response with `access_token` and `employee_id`:

```json
{"access_token": "issued-token", "employee_id": "EMP001"}
```

`POST /api/location` receives a single location sample per request and the
token in `Authorization: Bearer <token>`. JSON fields are `employee_id`, `lat`,
`lon`, `speed`, `battery_percent`, `is_charging`, `network_type`, `data_on`,
`wifi_on`, `gps_on`, `is_mock`, and `timestamp`. The server should accept
authenticated requests and return any 2xx response. The FastAPI endpoints are
not part of this Android module yet; login and upload need the backend to be
implemented and hosted.

## Build a debug APK

Install Android Studio or Android SDK Platform 35, JDK 17, and accept the SDK
licenses. From this directory:

```bash
./gradlew assembleDebug
```

The APK will be at
`app/build/outputs/apk/debug/app-debug.apk`. Install it on an employee device
only after setting the production HTTPS API URL and testing consent,
permissions, and location reporting on a physical Android phone.

Android may block a location-service restart after reboot if background
location permission is denied or restricted by device policy. In that case the
employee must reopen the app and start duty again.

## Download the APK from GitHub Actions

1. Commit and push the workflow and Android project to GitHub.
2. Open the repository's **Actions** tab and select **Android APK**.
3. Wait for the run triggered by the push to finish successfully. To build
   manually, use **Run workflow** and select the branch.
4. Open that completed run and download the **OPERATION-APK** artifact.
5. Extract the downloaded ZIP; it contains `app-debug.apk`.

The workflow uses JDK 17, installs Android SDK Platform 35, and caches Gradle.
If the FastAPI server is ready, add the HTTPS base URL ending in `/` as the
repository Actions secret `OPERATION_API_BASE_URL` before starting the run.
Without that secret the APK still builds, but it uses the placeholder API URL
and cannot log in to a real server.
