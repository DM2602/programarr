import { useDatabaseBackups } from "../../api/queries";
import { Logo } from "../../components/Logo";
import { Loading, Notice } from "../../components/ui";
import { useTitle } from "../../lib/useTitle";
import { BackupList } from "../settings/DatabaseSection";

/** The whole app while the database cannot be used: why, and the backups to restore. */
export function Recovery() {
  useTitle("Restore a backup");
  const { data, error } = useDatabaseBackups();
  return (
    <main className="mx-auto max-w-2xl px-4 py-12" data-recovery>
      <div className="mb-8 flex items-center gap-3">
        <Logo className="h-10 w-10" />
        <h1 className="text-2xl font-bold text-white">Restore a backup</h1>
      </div>
      {error ? (
        <Notice tone="red">{error.message}</Notice>
      ) : !data ? (
        <Loading />
      ) : (
        <div className="space-y-6">
          <Notice tone="red">{data.problem}</Notice>
          <p className="text-sm text-gray-300">Restore a backup, or start the version of Programarr that you used before. The current database is kept.</p>
          {data.backups.length ? <BackupList backups={data.backups} /> : <p className="text-sm text-gray-400">No backups in {data.folder}</p>}
        </div>
      )}
    </main>
  );
}
