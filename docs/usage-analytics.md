# Anonymous Usage Analytics

Lanius can send a small set of anonymous product events to help its developers
understand whether the app is used and which top-level features are useful.
This is **off by default**. An eligible release asks once on its first launch;
either answer is remembered and the question is never shown on later launches.
The choice can be changed under **Settings > Security & Privacy > Anonymous
usage analytics**.

## Data sent

Each event contains a random installation ID, random event and request delivery
IDs, the Lanius client and version, the stable or nightly release channel, the
operating-system family, and the event time.
Depending on the event it also contains one of:

- an app-open event;
- app-open, active-interface and proxy-activity durations in seconds;
- the identifier of a top-level feature that was opened, at most once per
  feature per app session; or
- the previous and current Lanius versions after an update.

Active-interface time counts while the Lanius window has focus and received
input in the previous five minutes. Proxy-activity time counts one minute after
a captured request. They are separate estimates: neither is a record of which
site or request was active.

Lanius never includes captured URLs, hosts, IP addresses, headers, bodies,
project names, error messages, plugin data, e-mail addresses or hardware
identifiers. It does not use PostHog Autocapture, error capture or Session
Replay.

## Identity and deletion

The desktop shell creates a random installation ID when analytics is enabled.
It is not tied to an account or a hardware identifier, but it remains stable so
daily and returning installations can be counted. Reinstalling Lanius or
turning analytics off and on creates a different installation.

Turning analytics off deletes the installation ID and all locally queued
events. The small local queue is stored separately from projects under the
Lanius application data directory. It is not included in project exports.

## Network and Lockdown behavior

Release builds send events directly to PostHog Cloud EU. The fixed endpoint is
guarded by the desktop shell before the connection starts and throughout the
request. While global or project Lockdown Mode is effective, Lanius neither
records nor sends analytics. It deletes a partial usage period and queued
events rather than sending them after Lockdown is disabled.

Events disable PostHog GeoIP enrichment. As with any HTTPS service, PostHog
necessarily sees the source address while accepting the network connection;
the analytics project should additionally keep PostHog's **Discard client IP
data** setting enabled.

Temporary network failures keep a bounded local queue for a later retry.
PostHog refusals caused by an invalid event are dropped rather than retried.
