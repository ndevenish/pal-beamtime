<!-- Copied from the xfel-pal repo (2024-06-27_Strategies.md): the operating procedure used during the June 2024 beamtime, kept for reference. -->

# Strategy for setup

Made `/pal/data/orville/2023-2nd-NCI-014` for software/pre-beamtime prep. Once
beamtime starts there will be a folder automatically made:

```
% ls /pal/data/orville/ue_240625_SFX/11:26:46
proc  raw_data  scratch
```

Approach was to put actual analysis output in `proc` and `proc/auto`, reductions
in `proc/reduce`.

# Strategy for keepup data collection

1. Update experiment.db to match runtime collection
2. Wait for files to appear on disk (transfer time, via `watch.py` although
   possibly evidence that this script causes corrupt H5 files by reading
   during transfer. OTOH, saw some files repeatedly fail to transfer when it
   was not running so IDK).
2. Submit range of jobs via `scripts/`
   ```
   condor_submit generate_xia2_run.htc -queue 'from seq 2362 2387 |' -batch-name 10hz_do
   ```
3. Wait for these to finish. Logs will appear in `logs/`.
4. Check for failures by clearing out complete collections from `logs/`, with
   utility scripts:
    - `clear_processed.sh` removes log files for successful processing
    - `clear_no_reflections.sh` removes logs for failed processing, but because
      there was no reflections found.
4.  After fixing/clearing partial analysis resubmit specific runs via:
    ```
    condor_submit generate_xia2_run.htc -queue 'in 2336,2337'
    ```
