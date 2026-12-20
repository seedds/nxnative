// Saves through a cloud folder (iCloud Drive), so the Mac app and the iPhone app of one game play on from the same save. Off unless DM_SAVE_SYNC names the folder
// (each app's launcher sets the folder the player chose in its Cloud saves: dm/mac/launcher.c from the Mac settings window, CloudSaves.m on the iPhone; "icloud" is iCloud Drive/nxnative Saves).
// The folder holds the game's files in <folder>/<title ID>/ (a folder named after the title ID is taken as the game's own), each a committed save with its capacity record (.size) packed
// into one file. iCloud replaces a file as a whole but syncs a folder file by file, and a save that is half one device's and half the other's is worse than either. Which files:
//   DM_SAVE_SYNC_USERS unset: save.dmsync holds user 1's save (DM_SAVE) with the device save (DM_SAVE_device); save_user<N>.dmsync user N's account save (N = 2..8).
//   DM_SAVE_SYNC_USERS set (a front end that knows who each user is; slot numbers name nobody across devices): one entry per user 1..8, comma-separated, each a stem of 1..40
//   letters, digits, '_' or '-' (that user's account save syncs as <stem>.dmsync, on every device the person plays, whatever their slot there) or '-' / empty / missing (that
//   user does not sync). "device" (any case) is no stem, and a stem given to two users syncs neither. The device save syncs on its own as device.dmsync, never in a person's file,
//   and lives in DM_SAVE_device even for a game that mounts no account save. Each part has its own sync state (<part folder>.sync, -backups, .pending, .pull) and store lock.
// A part is a user (0..7) or the device save (SS_DEVICE); every call that takes a save takes the part's own committed folder (save_sync_part_dir).
// When: the cloud's copy comes in at the game's first save mount (hle_fs.c, before the work directory is cloned from the committed save); the committed save goes out a few
// seconds after a Commit, on a thread of its own (the game never waits), when the iPhone app goes to the background, and from the Mac launcher once the host has exited.
// Which way: <DM_SAVE>.sync keeps the hash of the save last known to be the same here and in the cloud. Only the cloud's changed: it comes in; only this one changed: it goes out;
// both changed (played on both without syncing in between, or the first sync of a device that has a save of its own): the start decides. A front end that asks the
// player (the Mac and iPhone launchers, from save_sync_report below) sets DM_SAVE_SYNC_CHOICE (save_sync.c, read_choice): with no choice, neither replaces the other, the game plays on with this device's and nothing is sent;
// with one, the chosen save wins. Without DM_SAVE_SYNC_CHOICE the newer one wins. Only the start decides: a send replaces a cloud save only when it is no save, the
// one last synced, damaged, or the one the start chose against. A cloud that changed since (or that the start could not read) waits for the next start.
// Every save this replaces, here or in the cloud, is kept first in <DM_SAVE>-backups/<date> <side>; the newest 10 of each side stay.
// With sync on or off (unless DM_SAVE_BACKUPS=0), the first save mount also stages and atomically publishes a clone of the save the game starts from in
// <DM_SAVE>-backups/<date> start when its hash differs from the newest start copy's (checked via <backup>/.hash without re-hashing the backup); the newest
// 10 stay within a 256 MiB logical byte budget (always keeping at least the newest 1), and on iOS <DM_SAVE>-backups is excluded from device backups.
#pragma once
#include <stddef.h>
#include <stdint.h>

#define SS_HASH 32   // hex digits of a save's hash: the first 16 bytes of a SHA-256

typedef struct {
    char hash[SS_HASH + 1];   // over the paths, the guest names and the contents, not the dates: the same save has the same hash on every device
    int64_t saved;            // the newest file's modification time (seconds since 1970): which of two changed saves is newer
    char title[24], device[64];
    int files;                // regular files; 0 = no save
    int64_t bytes;            // their contents' size: tells the player a new game's save from one with progress (save_sync_report)
} ss_meta;

// ---- the parts (dm/host/tests/t_save_sync.c calls them) ----
// The committed save as it is on disk (save, and save + "_device"). 0 on success; m->files == 0: no save yet
int ss_scan(const char *save, ss_meta *m);
// Packs the save into one file. 0 on success; m receives what was packed
int ss_pack(const char *save, const char *title, const char *out, ss_meta *m);
// Reads a packed save and checks all of it (the header, every entry, the hash, the end marker); with `into`, unpacks it there as into/save, into/save_device, and any into/save.size / into/save_device.size.
// SS_READ_OK (0): verified; SS_READ_MALFORMED (1): confirmed damaged/truncated/invalid content; SS_READ_UNAVAILABLE (-1): could not be verified (I/O, allocation, extraction or unknown format version, with errno set)
enum { SS_READ_UNAVAILABLE = -1, SS_READ_OK = 0, SS_READ_MALFORMED = 1 };
int ss_read(const char *bundle, const char *into, ss_meta *m);
typedef enum { SS_KEEP, SS_PULL, SS_PUSH, SS_ASK } ss_way;
// Which way, from the three hashes ("" for none: no save here, no sync yet, nothing in the cloud). *both = both changed: then SS_ASK when a front end asks the
// player (`ask`), else the newer one by the times (the same time: this device's). No save in the cloud while this device has a sync base (it synced one there) counts as
// both changed too: the save may be removed, or not listed yet (iCloud on a folder picked again, after a reinstall), so it is asked about, not sent over at once
ss_way ss_decide(const char *local, const char *base, const char *remote, int64_t local_saved, int64_t remote_saved, int ask, int *both);

// ---- what a front end asks the player with (docs/frontends.md, The cloud saves folder) ----
// Before the start, the two saves as the game's first mount will compare them, in one line of key=value pairs (no newline):
//   sync=<0 off | 1 on> cloud=<1 read | 0 no save there (or a confirmed damaged file, which the mount replaces) | -1 not read or could not be verified>
//   local=<hash|-> saved=<secs> files=<n> size=<bytes> chash=<hash|-> csaved=<secs> cfiles=<n> csize=<bytes> cdevice=<model, e.g. iPhone17,1|-> sametitle=<0|1> conflict=<0|1> pull=<0|1>
// pull = a pull of the cloud's save did not finish (<save>.pull): what is in place may be half the cloud's, so conflict is 0; the start's mount puts this device's save back first
// conflict = both changed since the last sync (or this device has never synced and both have a save): the case the front end shows both saves for and answers with
// (with cloud=0: the cloud shows no save though this device synced one there; the front end asks before this device's is sent, answering local:none)
//   cfile=<the cloud file's name in <folder>/<title ID>, e.g. p_1a2b.dmsync | - with sync=0>: the file the mount syncs; a front end never builds the name itself
// DM_SAVE_SYNC_CHOICE=local:<chash> (local:none with no cloud save) or cloud:<chash>, both naming the cloud's save the player chose against; with no conflict it passes `ask`, and with cloud=-1 (or Play Without Sending) `offline` (the mount does not wait for or send to the cloud this session).
// It is the choice for the session's player (DM_USER); DM_SAVE_SYNC_DEVICE_CHOICE, the same grammar, is the one for the device save (SS_DEVICE), and DM_SAVE_SYNC_CHOICE=offline turns that off too.
// Other users the game mounts (a player picked in the game) sync without a choice: with either variable set, a save that changed on both sides is replaced on neither.
// `save` is the part's committed save folder (save_sync_part_dir), `title` the title ID, `folder` the cloud folder as DM_SAVE_SYNC would name it (NULL: DM_SAVE_SYNC itself), and
// `wait_ms` how long the cloud's file may take to come (<= 0: as long as the mount waits). Blocks that long at most: call it off the main thread.
// The part's file is the one the header names (with DM_SAVE_SYNC_USERS unset and DM_SAVE_SYNC_ONE_USER=1, users 1..7 do not sync: sync=0; neither does SS_DEVICE, which user 0 carries).
// 0 on success, -1 when the arguments do not fit or this device's save cannot be read
#define SS_DEVICE (-1)   // the device save as a part
int save_sync_report(const char *save, const char *title, const char *folder, int wait_ms, char *out, size_t n);
int save_sync_report_user(const char *save, const char *title, const char *folder, int part, int wait_ms, char *out, size_t n);
// The cloud file a part syncs with: 1 with its path in out, 0 when that part does not sync (sync off, '-', no such part) or the path does not fit
int save_sync_cloud_file(const char *title, const char *folder, int part, char *out, size_t n);
// A part's committed save folder from DM_SAVE (`base`): user 0 → base, user N → base_user<N+1>, SS_DEVICE → base_device. 0 on success, -1 when it does not fit
int save_sync_part_dir(const char *base, int part, char *out, size_t n);
// The part the device save syncs as: SS_DEVICE with DM_SAVE_SYNC_USERS set, else 0 (user 0's save.dmsync carries it)
int save_sync_device_part(void);

// ---- the host ----
// Process-level save store ownership (nonblocking OS-released flock on <base>.lock):
// Prevents competing processes (two host runs, or a host and the Mac launcher's post-exit upload) from racing
// on recovery, backup staging cleanup, transactional .work/.new trees, or capacity records.
// SS_LOCK_OK (0): store owned by this process; SS_LOCK_BUSY (1): another process holds it; SS_LOCK_ERR (-1): I/O or path error (errno set).
enum { SS_LOCK_ERR = -1, SS_LOCK_OK = 0, SS_LOCK_BUSY = 1 };
// Acquire persistent ownership for this process (reuses existing same-process ownership; OS releases on exit, crash, or execve via O_CLOEXEC).
int save_store_acquire(const char *base);
// Acquire temporary ownership when not already persistently owned by this process: returns SS_LOCK_OK and stores a release token in *token_out
// (passed to save_store_release(); releasing while persistent ownership is held leaves the persistent lock intact).
int save_store_acquire_temp(const char *base, uint64_t *token_out);
void save_store_release(uint64_t token);
// Give back every lock this process holds, persistent ones included. A session that ends in a process that goes on (a front end that starts the next game in it) registers this
// as its end, so the next game, a new image with its own locks, mounts the save instead of finding it in use by another process.
void save_store_release_all(void);

const char *dm_save_title(void);          // the title ID the cloud file is named after (hle_fs.c, from the game's profile): for a front end in the host's process (the iPhone launcher)
// The game's first save mount (hle_fs.c): acquires store ownership, puts back this device's save from a pull of the cloud's that did not finish (<save>.pull, whatever DM_SAVE_SYNC says),
// cleans leftover backup staging, brings the cloud's save in when it is the one to keep, keeps the start copy, and starts the sender.
// 0 (SS_LOCK_OK): the save may be mounted (whether or not the cloud's came in);
// 1 (SS_LOCK_BUSY): another process owns the save store (not mounted, not latched);
// -1 (SS_LOCK_ERR): it may not be mounted (an interrupted pull could not be put back, or the store lock could not be opened). A second mount gets the first's answer
int save_sync_mount(const char *save, const char *title);
// The mount of a part (a user 0..7 or SS_DEVICE); allow_choice: the session's player or the device save, which the front end's choice is for (the report, above).
// DM_SAVE_SYNC_ONE_USER=1 (with DM_SAVE_SYNC_USERS unset): only user 0 syncs, and only in a session user 0 plays. DM_SAVE_FIRST_FRAME=1: nothing is sent before the session's first
// frame (save_sync_confirm below), and a session that ends before it has its save put back at the next mount (save_sync.c, "a session before its first frame").
int save_sync_mount_user(const char *save, const char *title, int part, int allow_choice);
void save_sync_committed(void);           // a Commit went through (hle_fs.c, under its locks: it only wakes the sender)
void save_sync_committed_user(int part);
int save_sync_flush(int timeout_ms);      // sends now what was committed and not sent (the iPhone app going to the background): 1 = in step with the cloud, 0 = not (yet, or before the first frame)
void save_sync_confirm(void);              // the game showed its first frame (dm_session_first_frame): what the session committed may go to the cloud from now on
int save_sync_after_exit(const char *save, const char *title);   // the Mac launcher once the host has exited (a crash included): 1 = in step, 0 = not
int save_sync_after_exit_user(const char *save, const char *title, int part);
// The same send for a front end with no session to end (a save it put in place itself: a restore, a conversion), naming the cloud folder as save_sync_report_user does (NULL: DM_SAVE_SYNC).
// It replaces a cloud save by the rules of the send after the exit: only no save, the one last synced or a damaged file; a cloud save changed since waits for the next start, and so does a
// session's provisional save. 1 = in step (or the part does not sync), 0 = not: the store is in use, the cloud cannot be read or written now, or it waits for the next start
int save_sync_send_user(const char *save, const char *title, const char *folder, int part);

// ---- what the platform provides (weak defaults in save_sync.c: plain POSIX; save_sync_apple.m wraps both in NSFileCoordinator on Mac and iOS) ----
// Identity of the cloud file observed during fetch and checked under per-title write coordination before replacement:
// present == 0 means neither the file nor its .icloud placeholder existed; present == 1 names the regular file read via fstat.
typedef struct {
    int present;
    uint64_t dev, ino;
    int64_t size;
    int64_t mtime_sec, mtime_nsec;
} ss_cloud_id;

enum { SS_STORE_ERR = -1, SS_STORE_STALE = 0, SS_STORE_OK = 1 };

// Copies the cloud's file to a local one and records its destination identity in `id` when non-NULL.
// 1 = copied, 0 = there is none, -1 = failed
int front_save_sync_fetch(const char *cloud, const char *local, ss_cloud_id *id);
// Puts a local file at the cloud path, replacing only when the destination still matches `expected` while holding per-title write coordination.
// SS_STORE_OK (1) = replaced, SS_STORE_STALE (0) = destination changed (not replaced), SS_STORE_ERR (-1) = failed (errno set when applicable)
int front_save_sync_store(const char *local, const char *cloud, const ss_cloud_id *expected);
// Shared POSIX primitives (save_sync.c) used by the weak defaults and inside save_sync_apple.m's NSFileCoordinator accessors.
int ss_fetch_copy(const char *cloud, const char *local, ss_cloud_id *id);
int ss_store_conditional(const char *local, const char *cloud, const ss_cloud_id *expected);
// Marks the <save>-backups root as excluded from device backups on iOS so APFS clones do not multiply iCloud/Finder device backups (no-op on macOS and tests).
void front_save_backup_exclude(const char *dir);
// Shared component-copy implementation: checks and clones both committed save directories (<save>, <save>_device)
// and both regular capacity records (<save>.size, <save>_device.size) into <snap>*. Caller holds any host locks.
// Returns 0 on success, -1 on error (errno set; caller discards partial outputs via ss_discard_snapshot after unlocking).
int ss_snapshot_committed_unlocked(const char *save, const char *snap);
void ss_discard_snapshot(const char *snap);
// Takes one consistent snapshot of the committed save (both directories and both .size records) into <snap>*.
// hle_fs.c holds its path and mount mutexes once in their existing order and releases them before returning or discarding partial outputs;
// the weak default (with no host running, e.g. the standalone Mac launcher) calls ss_snapshot_committed_unlocked directly. 0 on success
int dm_fs_snapshot_committed(const char *save, const char *snap);
// DM_SAVE_SNAPSHOTS=<folder>: a copy of commit n of a part (user 0-based, or SS_DEVICE) into <folder>/<user + 1>-<n>/ (0-<n> for the device save), called by the commit under the fs locks; a thread then hashes it
// and writes the DM_EVENTS snapshot line (docs/frontends.md). Nothing when the switch is unset
void save_sync_snapshot_unlocked(const char *save, int user, int n);
