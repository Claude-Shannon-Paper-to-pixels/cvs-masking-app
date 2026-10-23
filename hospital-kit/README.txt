MASKING APPLICATION - HOSPITAL SETUP
=====================================

FIRST TIME (hospital IT, about 20 minutes)
1. Install Docker Desktop for Windows from docker.com. Restart if asked.
2. Open Docker Desktop and wait for "Engine running" (green, bottom left).
3. Docker Desktop > Settings > General > tick "Start Docker Desktop when you sign in".
4. Copy this folder to C:\masking
5. Double-click 1-LOGIN.bat
     Username: the username you were given
     Password: paste the access key you were given (nothing shows while pasting)
   You should see "Login Succeeded".
6. Double-click 2-START.bat (the first time it downloads the app: 5-10 minutes).
   You should see "Masking app is running."

EVERY DAY
Nothing to do. The app starts by itself when the computer starts.
Open the main portal, log in, click Upload.

WHEN YOU ARE TOLD AN UPDATE IS READY
1. Make sure nobody is uploading.
2. Double-click 3-UPDATE.bat
   You should see "Updated to the newest version."
Uploaded files are kept during updates.

TO STOP THE APP
Double-click 4-STOP.bat

DO NOT
- Delete the "masking-data" volume in Docker Desktop (it holds the uploaded files).
- Edit docker-compose.yml or .env.

PROBLEMS
Take a screenshot of the black window and send it to support.
