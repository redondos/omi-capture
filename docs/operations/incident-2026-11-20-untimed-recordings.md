# 2026-11-20: recordings on the pendant that its firmware will delete (mitigated)

Status: **mitigated 2026-12-02 03:19 UTC**. The pendant's clock is written, so its firmware no
longer deletes new recordings at start-up. Recordings made from 2026-11-20 until the pendant's last
restart before 2026-12-02 are gone; how much audio that was cannot be measured (see "Outcome").
Items under "Still open" remain.

Times are UTC. The Mac this was worked on runs at UTC-5.

## Summary

The owner's pendant (firmware 3.0.19) had never had its clock written. In that state the firmware
puts everything it records into files named `TMP_...`, and it deletes every `TMP_` file each time
it starts. A clock write rescues only the file in progress, and the pendant closes its file every
30 minutes. So each half hour of recording with the clock unset becomes a file that the next
restart of the pendant will delete.

The agent read part of this on 2026-11-20, reported it wrongly ("temporary files it dates once the
clock is first set") and offered the clock write as optional. Twenty minutes later it read the
rest, corrected itself and asked for the go-ahead as urgent. By the time of writing the request had
not been answered.

Data loss: none confirmed. At risk is all audio the pendant has recorded since it was switched on,
between 17:07:14 and 17:11:01, while nothing was connected to it: by 18:05, up to about 55 minutes
in two files, of which the first (up to 30 minutes) can no longer be rescued by a clock write.
These figures assume that the pendant stayed on and kept recording, which was not observed.

## Impact

- At risk: the recordings described above, at the pendant's next restart.
- Not affected: no audio was read from the pendant and nothing on it was deleted. One read-only
  connection of a few seconds was made (17:11:01), and nothing was written to the pendant. The app
  is not on the phone, so no journal and no upload is involved. The server is untouched.
- Going forward: until an app writes the clock once, every restart of the pendant deletes what it
  recorded before. After the first write the clock value is saved on the pendant and the files are
  no longer `TMP_` files; see "Still open" for what remains wrong then.

## Timeline

| Time (UTC) | Event | Evidence |
|---|---|---|
| 17:00:29, 17:07:14 | Two Bluetooth scans from the Mac see no pendant | mtime of `result.json`, `result2.json` |
| 17:11:01 | Third run connects: firmware 3.0.19, clock reads 0, owner reports a blinking red light | mtime and content of `result3.json` |
| 17:13:19 | Agent reports that the pendant "still records ... in temporary files it dates once the clock is first set", adds that it did not read what happens across a restart, and offers to set the clock on request | memory commit `7b98752` |
| about 17:15 to 18:00 | Owner asks about a firmware update, then says to continue; the offer is not taken up | conversation |
| by 17:31:23 | Agent reads `cleanup_audio_files_at_boot`, the rename rule and `init_rtc` in the 3.0.19 source | timestamp printed by the check that confirmed the call site |
| about 17:33 | Agent tells the owner the request is time-sensitive | `probe3.swift` written 17:33:41 |
| 17:34:29 | Clock tool built, not run | mtime of the `OmiClock` binary |
| 17:37:21 | Wrong claim corrected in the agent's notes | memory commit `be6f329` |
| about 17:38 to 17:41 | First file closes (30 minutes after switch-on) and can no longer be renamed | derived from the switch-on window |
| 18:05 | Request still unanswered | clock at time of writing |
| 2026-11-22 | Owner approves: "set the clock: approved". The session ends during preflight; nothing is written and nothing records that the approved step is still owed | conversation; no result file |
| by 2026-11-26 | Scratch directory with the clock tool is gone (`/tmp` cleared) | `ls` on 2026-11-26 |
| 2026-11-26 | Agent finds the approval unexecuted and asks again | conversation |
| 2026-12-02 03:10 | Clock tool rebuilt from the description in this document (`clock.swift`) | mtime of `OmiClock.app` |
| 2026-12-02 03:19:36 to 03:19:46 | Clock written. Before: 0. After: 1796181582, equal to the Mac's time (difference 0 s). Storage lists one file, 53,240 bytes, timestamp 0 | `clock-result.json` |
| 2026-12-02 03:19:56 to 03:20:03 | Read-only run (`--no-write`): the same file now carries timestamp 1796181567 (03:19:27 UTC), clock still running | `clock-verify.json` |

## Outcome (2026-12-02)

- The write took: the clock read 0 before and the Mac's time after, and the file being recorded was
  renamed with a real time at disconnect. Its name is 15 s earlier than the write, not later as
  this document predicted; the firmware dates the file, not the write.
- Data loss: on 2026-12-02 the pendant held a single file of 53,240 bytes (about 14 s of audio at
  the app's measured 14 MB/hour), begun after its last start. Every earlier recording since
  2026-11-20 had been deleted by the firmware at a restart, including the up to 55 minutes at risk
  on 2026-11-20. The total is unknown: nothing logs what the pendant recorded or when it restarted,
  and its microphone sleeps during silence, so on/off time does not give audio time.
- Not affected: the 53 KB file stays on the pendant, unread. Nothing was read from or deleted on the
  pendant by either run.

## Root cause

In the firmware, not in configuration or documentation (`BasedHardware/omi`, tag `Omi_CV1_v3.0.19`,
`omi/firmware/omi/src/`):

- `rtc.c`, `init_rtc`: with no saved time the clock stays invalid.
- `sd_card.c`, `create_audio_file_with_timestamp`: with an invalid clock a new file is named
  `TMP_<uptime>_<tag>.txt`.
- `sd_card.c`, `cleanup_audio_files_at_boot`, called from the storage worker's start: removes every
  file whose name starts with `TMP_`, and every file smaller than 10 kB.
- `sd_card.c`, `REQ_TIME_SYNCED`: a clock write renames only the current file, and only once the
  connection that wrote it has ended.
- `sd_card.c`, `should_rotate_file`: a new file every 30 minutes (`FILE_ROTATION_INTERVAL_MS` in
  `lib/core/sd_card.h`).

## What the agent got wrong

1. At 17:13 it stated that the pendant dates its temporary files when the clock is first set. It
   had searched the source for the rename function and read its call sites, not the function's
   condition or the start-up path. It said it had not read the restart path, and still gave the
   dating as fact and the clock write as optional. That cost about 20 minutes, during which the
   first file could still have been rescued.
2. It advised against a firmware update and said M2 could be written for 3.0.19 "with no firmware
   risk" before reading 3.0.19's storage code. That code deletes each recording as soon as it has
   sent it, without waiting for the phone, which is a weakness later firmware removes.
3. At 17:33 it put the urgent request into running text and went on building. The request sat
   unanswered for over half an hour. Ending the turn on the question might have reached the owner
   sooner.
4. The first version of the M2 copy logic threw away any received piece whose timestamp prefix did
   not match. On this firmware a discarded byte is gone once the pendant deletes the recording.
   Found on review before any run against the pendant, and removed.
5. When the owner approved the write on 2026-11-22, the session stopped at preflight and the agent
   left no record that the approved, time-critical step was still owed. It sat for ten days, and
   the clock tool in `/tmp` was lost in that time. The step was found only because the owner asked
   "whats next?". An approved fix for active data loss should be done in the turn it is approved,
   or written down as owed in a place the next session reads first.

## Fix

Applied 2026-12-02 03:19 UTC with the owner's go-ahead of the same day ("go"), using the tool
below, rebuilt as `/tmp/omi-capture-scratch/probe/clock.swift`. It adds `--no-write` for a
read-only check.

```sh
cd /tmp/omi-capture-scratch/probe
open -W -n OmiClock.app --args /tmp/omi-capture-scratch/probe/clock-result.json --list
cat clock-result.json
```

The tool writes the Mac's time as four little-endian bytes to characteristic `19B10031`, reads the
clock back from `19B10032`, and with `--list` sends the one-byte list command `0x10` to storage. It
reads no audio and deletes nothing. It refuses to write to firmware other than 3.0.19. The
connection costs a few seconds of audio, which the pendant drops while something is connected
without listening. The tool lives in a scratch directory; if that is gone, the app's own first
connection does the same write (`PendantLink`, time service).

The lasting fix is the app on the phone: it writes the clock at every connection.

## Why it was not seen earlier

- The pendant's only sign of an unset clock is a blinking red light. Nothing else reports it.
- Omi's published protocol page does not describe the storage rules. They are only in the source.
- The agent searched for names instead of reading the start-up path.

## Verification

The firmware rules:

```sh
gh api -H "Accept: application/vnd.github.raw+json" \
  "repos/BasedHardware/omi/contents/omi/firmware/omi/src/sd_card.c?ref=Omi_CV1_v3.0.19" > /tmp/sd_card.c
grep -n -A 12 'static void cleanup_audio_files_at_boot' /tmp/sd_card.c | head -5
grep -n 'bool is_tmp\|bool is_small\|cleanup_audio_files_at_boot();' /tmp/sd_card.c
grep -n -A 9 'case REQ_TIME_SYNCED' /tmp/sd_card.c
grep -n -A 4 'static bool should_rotate_file' /tmp/sd_card.c
```

After the fix: `clock-result.json` has `"clockWriteAccepted": true` and `clockAfterMinusMacSeconds`
within two seconds of zero, and the pendant's red light stops blinking. A second run with `--list`
then shows the file that was in progress with a timestamp other than 0; files that had already
closed keep timestamp 0.

That the app leaves untimed recordings alone and counts them:

```sh
export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
swift test --filter OfflineDrainTests
```

## Prevention

Landed with this write-up:

- The app writes the clock at every connection (M1), which ends the `TMP_` state for good after the
  first write, because the pendant saves the time.
- The app counts recordings without a time on its screen (`Without a time, left there`) and never
  reads or deletes them (M2).
- The README's "What M2 does" states these firmware rules.
- The M2 copy logic keeps every byte it receives and counts a recording that arrives with another
  size than the pendant listed.

Still open. None has an issue number: this directory is not a git repository yet, and the agent
does not post to GitHub without the owner's say.

1. Done 2026-12-02: the pendant's clock is written.
2. Done 2026-12-02: the owner removed SideStore ("we can remove sidestore"), and Omi Capture is
   installed on the phone under the free team. Its profile expires 2026-12-09 03:20 UTC; after that
   the app stops launching until it is rebuilt. The app writes the clock only while it runs and
   connects, so the pendant is protected by the saved time, not by the app, between rebuilds.
3. Decide whether the app should copy untimed recordings with an estimated time. That needs a
   field in the upload contract that marks a time as estimated (deployment repo).
4. After the first clock write the pendant restarts each time from the last time written, so what
   it records between a power-on and the next connection is dated too early. The app has no
   correction for that.
5. On 3.0.19 the pendant deletes a recording once it has sent it. If the connection drops in that
   instant, up to about two seconds at the end of the recording are lost. Later firmware lets the
   phone confirm first; the update itself carries the risks listed in the session of 2026-11-20.
6. The plan in the deployment repo still describes M2 as ring-buffer commands and does not mention
   any of the above.
