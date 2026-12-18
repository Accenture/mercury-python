- [x] **Release v4.12.33 - SHIPPED 2026-12-11 (UTC), in lockstep with the Node.js pack and with the engines' 4.12.33.**
  PR #113, merge `2f523a2` = tag `v4.12.33`; the GitHub release 04:51:45Z; on PyPI at 05:06:58Z (wheel) and 05:06:59Z
  (sdist), the published files' SHA-256 equal the built files' and their contents the tag's. The pack moved from
  4.12.31, having had nothing to catch up at the engines' 4.12.32. The log rules and the filter were driven live
  from both engines on 2026-12-06; what was merged after that drive was not driven from an engine, and the release
  was published without a further drive. **Lesson:** a release summary says which drive covers which entry, so
  that what no drive covers is the maintainer's to see before the publication ([[conv-release-interop-gate]]).
  - origin: 2026-12-11-042355
  → serves: vision-mercury-python
  <!-- id: release-4-12-33 | created: 2026-12-11 | last_used: 2026-12-11 | uses: 1 | tier: archive-candidate | origin: 2026-12-11-042355 -->
