import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, unwrap, type Schemas } from "../../api/client";
import { useRunJob } from "../../api/jobs";
import { useDatabaseBackups } from "../../api/queries";
import { Button } from "../../components/Button";
import { useDialogs } from "../../components/Dialogs";
import { Badge, Card, Loading, Notice } from "../../components/ui";
import { dateTime, fileSize, timeUntil } from "../../lib/format";
import { Row, SettingsSection } from "./fields";

type Backup = Schemas["DatabaseBackup"];

const KINDS: Record<Backup["kind"], string> = { nightly: "Nightly", manual: "Manual", "before-restore": "Before restore" };

export function DatabaseSection() {
  const { data, error } = useDatabaseBackups();
  const run = useRunJob();
  const { confirm } = useDialogs();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  if (error) return <Notice tone="red">{error.message}</Notice>;
  if (!data) return <Loading />;

  const perform = async (...args: Parameters<typeof run>) => {
    setBusy(true);
    await run(...args);
    setBusy(false);
  };
  const restore = async (backup: Backup) => {
    const ok = await confirm({
      title: `Restore the backup from ${dateTime(backup.made_at)}?`,
      body: "Settings, linked sets, exclusions and flows return to that time. Poster files and collections in Plex stay as they are. Running jobs stop. The current database is backed up first.",
      confirm: "Restore",
      danger: true,
    });
    if (!ok) return;
    await perform(() => unwrap(api.POST("/api/database/restore", { body: { name: backup.name } })), "Restoring database…", {
      onDone: () => void queryClient.invalidateQueries(), // everything on screen came from the other database
    });
  };

  return (
    <SettingsSection title="Backups">
      <Row label="Nightly backup">
        <p className="pt-2 text-gray-200" data-next-backup>Next {timeUntil(data.next)}</p>
      </Row>
      <Row label="Kept">
        <p className="pt-2 text-gray-200">
          {data.keep.nightly} nightly, {data.keep.manual} manual, {data.keep["before-restore"]} before a restore
        </p>
      </Row>
      <Row label="Folder">
        <p className="pt-2 font-mono text-xs break-all text-gray-200">{data.folder}</p>
      </Row>
      <div className="py-5">
        {data.backups.length > 0 && (
          <Card className="mb-4 divide-y divide-gray-700">
            {data.backups.map((backup) => (
              <div key={backup.name} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3" data-backup={backup.kind}>
                <div className="min-w-0 flex-1">
                  <p className="text-sm text-gray-100">{dateTime(backup.made_at)}</p>
                  <p className="text-xs text-gray-400">{backup.problem ?? fileSize(backup.bytes)}</p>
                </div>
                <Badge tone={backup.kind === "nightly" ? "indigo" : "gray"}>{KINDS[backup.kind]}</Badge>
                <Button size="sm" onClick={() => void restore(backup)} disabled={busy || backup.problem !== null} aria-label={`Restore ${dateTime(backup.made_at)}`} data-action="restore-database">
                  Restore
                </Button>
              </div>
            ))}
          </Card>
        )}
        <Button size="sm" onClick={() => void perform(() => unwrap(api.POST("/api/database/backups")), "Backing up database…")} disabled={busy} data-action="back-up-database">
          Back up now
        </Button>
      </div>
    </SettingsSection>
  );
}
