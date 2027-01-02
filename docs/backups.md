[← Programarr](../README.md)

# Database backups

Programarr keeps what you set up in one database. It backs this database up every night and can go back to any
of these backups.

[What is in a backup](#what-is-in-a-backup) · [Restore](#restore) · [After a restore](#after-a-restore) · [A copy on another disk](#a-copy-on-another-disk) · [When the database cannot be used](#when-the-database-cannot-be-used) · [Go back to an older version](#go-back-to-an-older-version)

## What is in a backup

Settings with the keys of your services, linked sets, the match log with your corrections, exclusions, flows and
their history, collections, the Home screen, and the options of overlays. Keep backups private.

Poster files are not in it. They are in your media folders, and their copies, the archive, and the clean originals of
overlays are in the `data` folder.

| Backup | When | Kept |
| --- | --- | --- |
| Nightly | At 03:00 in the time zone of the container (`TZ`). When Programarr was off, at the next start. | 7 |
| Manual | **Back up now** under **Settings › Database** | 3 |
| Before restore | Right before you restore another backup | 3 |
| Before update | Right before a new version of Programarr changes the database. Without this backup there is no update. | 5 |

Nightly and manual backups are checked before an older one is deleted. When a nightly backup fails, Discord gets a
message and Programarr tries again every hour.

## Restore

Open **Settings › Database** and choose **Restore** next to a backup. Running jobs stop, and Programarr goes on with
the restored database without a restart. To undo it, restore the backup marked **Before restore**.

Backups from an older version are brought up to date. One from a newer version cannot be restored.

## After a restore

- Programarr reads all folders. Posters it wrote after the backup are recognised: they stay, follow their set again,
  and keep their clean original. Overlays are drawn again with the options of the backup.
- When version 0.1.5 or earlier drew new overlays on a poster after the backup, the poster counts as changed by someone
  else. Choose a poster for the title again, then Programarr keeps it up to date.
- Flows wait for their next regular time.
- The sign-in to MediUX and the addresses for webhooks stay as they are now.
- Radarr, Sonarr, Plex, and MDBList do not go back. A collection, playlist, or list that a flow made after the backup
  is no longer known to Programarr: the flow makes a second one, or reports that the name is taken. Delete the old one
  under **Collections › Other**, in Plex, or on MDBList.
- Overlays that went live after the backup stay on the posters, while the library is in dry run again. To take them
  off, choose **Go live** and then **Remove overlays**.

## A copy on another disk

The backups are in `data/database-backups`, on the same disk as the database. Include the `data` folder in the backup of
your server, or mount a folder from another disk in `docker-compose.yml`:

```yaml
    volumes:
      - ./data:/data
      - /mnt/nas/programarr:/data/database-backups
```

The user from `PUID` and `PGID` needs write access to it. A backup from elsewhere appears in the list when you put it
into this folder under a name like `programarr-2027-01-01-030000-manual.db`.

## When the database cannot be used

Programarr then starts with a page that lists the backups and says what is wrong:

- The database comes from a newer version, because you went back to an older one.
- An update of the database failed. Nothing in it was changed then.
- The database is damaged.

Sign in as usual and choose **Restore** next to a backup. Programarr goes on with it without a restart, and keeps the
database from before as **Before restore**. Until then, flows, webhooks, and all other pages are off.

The container stays healthy meanwhile, so that a reverse proxy still leads to the page. `/health` answers with
`"ok": false`.

## Go back to an older version

1. Set the older version in `docker-compose.yml` and run `docker compose up -d programarr`.
2. Open Programarr. If the newer version changed the database, you see the list of backups. Choose the latest one
   marked **Before update**.

What you changed after that backup is gone. If you update again later, you can restore the one marked
**Before restore** in the newer version.

Version 0.1.5 and earlier do not have this page. For them, put the backup in place by hand:

```sh
docker compose stop programarr
mkdir data/broken && mv data/programarr.db* data/broken/
cp data/database-backups/programarr-2027-01-01-030000-before-update.db data/programarr.db
docker compose up -d programarr
```

Then choose **Rescan all folders** under **Settings › About**. This also works when Programarr does not start at all.
