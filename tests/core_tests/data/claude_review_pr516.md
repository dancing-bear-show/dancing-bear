**Claude finished @brian-sherwin's task in 3m 36s** —— [View job](https://github.com/dancing-bear-show/dancing-bear/actions/runs/49424230975)

---
### Review of PR #516

- [x] Read diff
- [x] Check `restore_plan` against `MergePlan` / `to_yaml_export` / `build_mobileconfig`
- [x] Check `classify_to_folder` changes (probed with a script)
- [x] Check install-failure reporting
- [x] Post review

Overall the change is clean and small. I found one 🟡 behaviour regression in the new filing priority and a few minor issues. Nothing is blocking.

---

### 🟡 The vendor rule overrides the curated `com.apple.*` entries

`src/phone/layout_merge.py:270-273`: vendor-prefix overlap now runs **before** `_BUNDLE_OVERRIDES`. `com.apple` is a platform prefix, not a vendor grouping. Almost every layout has an Apple app in some folder, so this rule hides the ~10 non-`Apple` Apple overrides (`iBooks`/`podcasts`/`tv`/`Music` → Media, `facetime`/`MobileSMS` → Social, `Fitness`, `news`, `mobilecal`/`reminders` → Work).

I ran a probe with folders `{Apple: [Maps, Home, calculator], Media: [com.apple.Music], Health: [com.apple.Health, …]}`:

```
com.apple.tv       Media -> Apple
com.apple.podcasts Media -> Apple
com.apple.Fitness  Misc  -> Apple
```

A `Media` folder exists and already contains Apple Music, yet TV and Podcasts now go to `Apple`, because that folder has the most `com.apple` members. The PR body's "Measure → Apple instead of Apple Tools" miss is likely the same effect.

`test_vendor_match_beats_stale_override` is right for `com.google`, but the same reasoning backfires for `com.apple`. Here are some options, cheapest first:
- Skip step 1 for a small set of platform prefixes (`com.apple`). Those apps then fall through to overrides, the category map, and category agreement.
- Or require the vendor match to be dominant, e.g. vendor members are at least half of the folder, so one Apple app in `Media` doesn't decide it.
- Either way, add a test with `com.apple.tv` + a `Media` folder.

[Fix this →](https://claude.ai/code?q=In%20src%2Fphone%2Flayout_merge.py%20on%20branch%20fix%2Fphone-restore-and-filing%2C%20classify_to_folder%20step%201%20(vendor-prefix%20overlap)%20shadows%20_BUNDLE_OVERRIDES%20for%20com.apple.*%20apps%20(e.g.%20com.apple.tv%20goes%20to%20Apple%20instead%20of%20Media).%20Exclude%20platform%20prefixes%20like%20com.apple%20from%20_vendor_folder%20so%20they%20fall%20through%20to%20overrides%2Fcategory%2C%20and%20add%20a%20test%20in%20tests%2Fphone_tests%2Fmerge%2Ftest_phone_layout_merge.py.&repo=dancing-bear-show/dancing-bear)

### 🟢 Minor

1. **Filing order changes the result.** `layout_merge.py:405-406` passes `acc.folders_by_name`, which `_file_apps_into_folders` changes as it goes. An app filed early adds to the vendor and category counts for later apps. The result is still deterministic for a given input, but re-ordering `to_file` can change where apps land, and one misfile can pull more apps after it. To avoid this, score against a snapshot (`{k: list(v) for k, v in acc.folders_by_name.items()}`) taken before the loop.
2. **"Faithful" renames duplicate folders on the device.** `layout_restore.py:33` changes the second `Work` to `Work (2)`, and that name goes into the profile as the folder's display name. The output is no longer exact for layouts with duplicate names. The README says so, but the PR's "matched the export exactly" result only holds when there are no duplicates. You could mention this in the `--faithful` help text, or warn on stderr when a rename happens.
3. **A trailing empty page is dropped.** The export leaves out widgets, so a last page with only widgets becomes `{"apps": [], "folders": []}`. `_build_pages_from_spec` never calls `add_*` for it, and `_build_pages_items` stops at `max(self.pages)`. Empty pages in the middle are kept, so this only changes the page count when the last page has only widgets.
4. **Conservation isn't checked for `--faithful`.** `merge-folders` calls `verify_conservation`. Doing the same in `PlanProcessor` for the restore path would be cheap and would catch any future export-shape drift.
5. **Output formatting.** `cmd_merge.py:261` prints the first output line on the same line as `cfgutil output:`, and the remaining lines start at column 0. Putting the tail on its own line (`"cfgutil output:\n" + tail`) is easier to read. This is cosmetic.

### ✅ Looks good
- `restore_plan` produces exactly the shape `build_mobileconfig` reads. `pins` = page-1 apps, `dock` comes from the plan, and integer page keys are sorted with `coerce_int`, so page 10 sorts after page 2.
- Leaving out the dump folders through `_collect_existing_folders` means the vendor/category rules can't file apps back into `Other`. `exclude=fallback` also keeps `Misc` from attracting more apps.
- `_category_folder` ignores the uninformative `Utilities` category, and ties break alphabetically everywhere.
- `--faithful` keeps the default behaviour unchanged, and `kind` gives a clear message on output.

**Verification note:** I tried `make test TESTS="discover -s tests/phone_tests -t ."` here, but it hadn't printed a `Ran N tests` line after several minutes, so I stopped it. I can't confirm a test result from this run; CI is the authoritative check. The `com.apple` probe above ran against the branch's `src/`.
