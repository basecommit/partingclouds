# iCloud shared albums: API notes

Reverse-engineered from the icloud.com Photos web app (`applications/photos3`, build `2642Build18`) and from read-only calls made in a signed-in session on 2026-12-14. These endpoints are undocumented and can change without notice. Nothing here comes from Apple documentation.

Status legend: **confirmed** = seen in a live response. **from code** = read from the web app's JavaScript, not yet seen live.

## Summary

| | Public link (`/sharedalbum/#<token>`) | Signed-in member |
|---|---|---|
| Auth | none: the token is the secret | iCloud web session cookies + `dsid` |
| Albums visible | only albums with "Public Website" on | every album you own or subscribe to (confirmed: 32) |
| Items | `webstream` + `webasseturls` | `webgetassets` (CloudKit-style records) |
| Comments and likes | **not included** (confirmed) | `getcomments`, per item (confirmed) |
| Best file | 720p transcode / poster frame | `resOriginalRes` (confirmed) |
| Media download | signed URL, no cookies | signed URL, **no cookies** (confirmed) |

Conclusion: the public path can't meet the MVP. The signed-in path is required for metadata and comments. Media downloads don't need the session.

## Public path (current adapter)

- `POST https://p01-sharedstreams.icloud.com/<token>/sharedstreams/webstream`, body `{"streamCtag": null}`. HTTP 330 with `X-Apple-MMe-Host` redirects to the album's partition (confirmed).
- Response keys (confirmed): `items, itemsReturned, locations, photos, streamCtag, streamName, userFirstName, userLastName`.
- Photo keys (confirmed): `batchDateCreated, batchGuid, caption, contributorFirstName, contributorFullName, contributorLastName, dateCreated, derivatives, mediaAssetType, photoGuid`. There is no `comments` key.
- Derivative keys (confirmed): `checksum, fileSize, height, width, state`. **All values are strings.** Video derivative ids: `360p`, `720p`, `PosterFrame`.
- `webasseturls`, body `{"photoGuids": [...]}`; `items` is keyed by checksum, each with `url_location, url_path, url_expiry` (confirmed). `url_path` has no usable file extension.
- Tokens: older links are `B0…` (base62). Newer links are `D2…` and may contain `-`.
- `/photos/#/sharedalbums/sa,<UUID>` links are internal CloudKit record ids. They are not share tokens (the share API returns 404).

## Signed-in path

### Request conventions (confirmed)

- Every call: `POST`, `credentials: include`, `Content-Type: text/plain;charset=UTF-8`, body = JSON payload or `"{}"` when there is none. Sending no body returns 400.
- Query string on every call: `clientBuildNumber, clientMasteringNumber, clientId, dsid`.
- **Account-level calls** go to `https://pNN-sharedstreams.icloud.com/<dsid>/sharedstreams/<op>` (the `dsid` is numeric).
- **Album-level calls** go to the album's `albumlocation` + `<op>`. The `albumlocation` is `https://pNN-sharedstreams.icloud.com/<v2… 35-char album token>/sharedstreams/`, and each album can be on a different partition.
- `webgetalbumslist` is slow: 66–69 s, both in the web app and when called directly. Clients need a timeout of at least 120 s. Album-level calls are fast (under 2 s for 4 items with comments).

### Operations

| Op | Base | Payload | Response |
|---|---|---|---|
| `webgetalbumslist` | account | none | `{albums: [Album], rootctag, callerId}` (confirmed) |
| `webgetalbumview` | account | `{albumguids: [...]}` | `{albums: [Album + sharinginfo], callerId?, rootctag?}` (from code) |
| `webgetsharinginfos` | account | `{albums: [{albumguid, ownerdsid}]}` | `{albums: [{albumguid, sharinginfo: [Member]}]}` (confirmed) |
| `webgetkeyasset` | account | `{albumguids: [...]}` | `{albums: [{albumguid, keyAsset, keyMaster}]}` (from code) |
| `webgetassetcount` | album | `{albumguid}` | `{albumassetcount}` (confirmed, number) |
| `webgetassets` | album | `{albumguid, offset, limit, albumctag?}` (+ `clientOrgKey`) | `{records: [CPLAsset, CPLMaster, …]}` (confirmed) |
| `getcomments` | album | `{albumguid, assetguid}` (+ `clientOrgKey`) | `{albumguid, assetguid, comments: [Comment]}` (confirmed) |

`offset` and `limit` are sent as **strings**. **`limit` is the end of the range (exclusive), not a page size**: the web app sends `offset: startRank, limit: endRank + 1`. A request with `offset: 50, limit: 50` returns nothing (confirmed live: every album stopped at 50 items before this was fixed). Write operations (`addcomment`, `deletecomment`, `webputasset`, `deleteassets`, `subscribe`, `unsubscribe`, `share`, `unshare`, `setalbumpublic`, `sharedcollections/*`) exist and must never be called by PartingClouds.

### `clientOrgKey`

The wrapper is `(key, payload) => key ? {clientOrgKey: key, ...payload} : payload`: a plain field, not encryption. The key comes from a CloudKit record of type `DBRMetadata` in the album's zone in the Photos container's shared database. Only albums with `requiresminimumos: true` need it. None of the 32 albums tested has that flag yet.

### Album record

- Seen live: `albumguid, ownerdsid, albumctag, albumlocation, attributes{name, allowcontributions, ispublic, creationDate (number), creatorbundleid?}, sharingtype, iswebuploadsupported, publicurl?`.
- From code (not yet seen): `personid, firstname, fullname, appleid, publictoken, hasfailure, failedinvitations, lastModified, requiresminimumos, _deleted, sharedCollectionZoneIdentifier, sharedCollectionMigrationState, sharedCollectionMigrationExpungeDate`.
- `sharingtype` values: `owned | subscribed | pending | unsubscribed | rejected | unknown | unshared`. Seen live: `owned`, `subscribed`.
- Migration state values (from code): `0 UNKNOWN, 1 IN_PROGRESS, 2 COMPLETED, 3 FAILED, 4 CANCELLED, 5 VERIFYING, 6 UNARCHIVED`, plus `ARCHIVED` / `MIGRATING` labels.
- **`sharedCollectionMigrationExpungeDate`** appears to be when Apple deletes the old album after migrating it to "Shared Collections". PartingClouds should record it and warn. No album had it yet.

### Member record (`sharinginfo`, confirmed keys)

`personid, firstname, lastname, fullname, email, phonenumbers, invitationguid, sharingtype, subscriptiondate, hascontributed`.

This is the only source of display names: comments and items carry only a `personid`. The caller's own `personid` is the album list's `callerId`. PartingClouds should keep only `personid → fullname/firstname/lastname`, not emails or phone numbers.

### Comment record (confirmed)

All values are strings. Keys seen: `personid, comment, commenttype, commentposition, commenttimestamp, commentservertimestamp, createdbyme, candelete, iscaption, isbatchcomment`. The code also allows `firstname, lastname, fullname, deletedcommentposition`.

| `commenttype` | Meaning | Text |
|---|---|---|
| `"0"` | comment; `iscaption: "1"` marks the poster's caption | `comment` |
| `"1"` | like | none |

- Timestamps are seconds since 2001-01-01 UTC (Apple reference date) as decimal strings, e.g. `"657000000.123456"`. Unix time = value + 978307200.
- `commentposition` is the order within one item.
- `isbatchcomment: "1"` marks a comment on a whole post (batch). Not seen live.
- `assetguid` is the `CPLAsset` record name (confirmed).

### Item records (confirmed)

`webgetassets` returns CloudKit JSON records, `{recordName, recordType, fields: {name: {value, type}}, …}`, in `CPLAsset` + `CPLMaster` pairs. Each `CPLAsset.masterRef.value.recordName` names its master (20 of 20 linked).

- `CPLAsset` fields seen: `addedDate, adjustmentRenderType, assetPosition, assetServerTimestampRefSec, batchCreateDate, batchGroupId, contributedBy, duration, filenameEnc, masterRef`. The code also allows `captionEnc, assetBatchId, likeCount, likedByCaller, dynamic_HLSPlaylistURL`.
- `CPLMaster` fields seen (video): `dataClassType` (2 = movie), `filenameEnc` (BYTES, base64 filename), `originalCreationDate`, `resourceState`, and for each of `resOriginal`, `resVidMed`, `resVidSmall`, `resJPEGMed`: `…Res, …FileSize, …FileType, …Fingerprint, …Width, …Height`. Photos are expected to add `resJPEGFull/Large/Thumb`.
- Resource value (`type: ASSETID`): `{downloadURL, size, fileChecksum, referenceChecksum, wrappingKey, owner, pcsInfo}`.
- `downloadURL` is on `cvws.icloud-content.com` and signed via query parameters (`o, v, z, x, a, e, r, s`; `e` looks like an expiry). It downloads **without cookies** and supports `Range` (206, MP4 `ftyp` header confirmed).
- For the tested album, `resOriginalRes` was 720×1280. Apple already stores shared-album videos at 720p, so the original is no better than the public 720p derivative for these. It's still the best available, and photos and newer albums may differ.

## Design implications for PartingClouds

1. A signed-in session is needed for the album list, item records, comments and member names. Media URLs work without it.
2. One authenticated call (`webgetalbumslist`) discovers every album, so users don't need share links.
3. Comment authors must be resolved through `webgetsharinginfos`, which also returns contact details that PartingClouds should drop.
4. Likes are worth keeping as their own type: they're part of the social record.
5. Track migration fields per album and warn before `sharedCollectionMigrationExpungeDate`.

## Bridge findings (2026-12-14, first live sync)

- `https://setup.icloud.com/setup/ws/1/validate` (POST, `{}`) from the signed-in tab returns `dsInfo.dsid`, `dsInfo.fullName`, and `webservices.sharedstreams.url` (`https://pNN-sharedstreams.icloud.com:443`). That's enough to build the account base without reading cookies.
- icloud.com's CSP `connect-src` allows only Apple hosts, so the tab can't fetch `127.0.0.1`. The bridge uses a pop-up on the PartingClouds origin and `postMessage` instead. COOP `same-origin-allow-popups` keeps the opener link.
- In `webgetassets` resources, **`value.size` is `0`**. The real byte size is the separate `<prefix>FileSize` field (for example `resOriginalFileSize`).
- `downloadURL` already ends in the real filename (`…/IMG_3202.mp4?o=…`). There is no `${f}` placeholder in these records.
- Master record names can contain `+` and `/`. The URL path uses a URL-safe variant, but `masterRef` matches the record name exactly.
- `CPLAsset` also carries `locationISO6709Enc` (base64 ISO 6709 location). PartingClouds keeps it in `raw_json`.
- Comment `commentposition` is per type: a caption and a like on one item can both be position `0`/`1`. PartingClouds' comment id is `<commenttype>-<commentposition>`.
- Signed URLs carried `e=` about three hours ahead of the request time.

## Open questions

1. Session handling is solved by the browser bridge (no credentials leave the browser). Native Apple ID sign-in (SRP + 2FA) would allow unattended syncs; not built.
2. Photo records (as opposed to video) haven't been seen live yet.
3. Albums with `requiresminimumos` haven't been seen live yet. They need the `DBRMetadata` lookup for `clientOrgKey`.
