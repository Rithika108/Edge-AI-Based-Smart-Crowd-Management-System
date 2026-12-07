# Edge-AI-Based-Smart-Crowd-Management-System
Real-time AI system for smart crowd monitoring using Edge AI, YOLOv8 &amp; Deep Learning. Detects crowd density, counts people &amp; alerts for overcrowding to improve public safety.

## Automatic guard email alerts

Register the guards, then choose **Email Settings** in the dashboard and enter your
SMTP host, port, sender address, username, and app password. Alerts are sent to the
registered guards when occupancy reaches near capacity (75%) or is overcrowded (100%).
Each email includes the total count, max capacity, occupancy percentage, status, and
the action **Stop Entry**. Alerts are limited to one every five minutes.

The SMTP password is held only in the running application's environment and is not
written to the configuration file. Enter it again after restarting the application,
or set the `SMTP_PASSWORD` environment variable before launch.
