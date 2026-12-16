# 0007. Session video is optional in Phase 1

Status: Accepted (recommended default, revisable)

## Context

Video capture (`tabCapture` + offscreen document + `MediaRecorder`) is the most fragile part of the
recorder: it needs a user gesture, allows one stream per tab, and must survive the MV3 service
worker lifecycle. Steps, console and network already deliver most of the value.

## Decision

In Phase 1 video is optional and controlled by a flag. A session without video is valid
(`meta.capture.video: false`, every `video_offset_ms` null). A tabCapture spike
([spike-tabcapture.md](../specs/001-recorder-roadmap/spike-tabcapture.md)) must show a recording of
5 minutes without loss before video is enabled by default.

## Consequences

- Phase 1 can ship even if video proves unreliable.
- Consumers (generators, bug conversion, MCP tools) must handle a missing video.
- Bug reports reference the video offset only when it exists.
