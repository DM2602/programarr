import { ArrowDownIcon, ArrowUpIcon, ClipboardDocumentIcon, TrashIcon } from "@heroicons/react/24/outline";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, type FormEvent } from "react";
import { Link } from "react-router";
import { api, errorText, unwrap, type Schemas } from "../../api/client";
import { useRunJob } from "../../api/jobs";
import { useBackup, useMediuxAccount } from "../../api/queries";
import { Button } from "../../components/Button";
import { useDialogs } from "../../components/Dialogs";
import { useToast } from "../../components/Toasts";
import { copyText } from "../../lib/clipboard";
import { fileSize, plural, safeHttpUrl } from "../../lib/format";
import { CheckRow, NumberField, Row, SaveBar, SecretField, SelectRow, ServiceSection, SettingsSection, TestButton, TextField, typed, useSettingsForm, type Form } from "./fields";

type View = Schemas["SettingsView"];
type Designer = Schemas["Designer"];

function SettingsForm({ form, children }: { form: Form; children: React.ReactNode }) {
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void form.save();
  };
  return (
    <form onSubmit={submit} data-settings>
      {children}
      <SaveBar form={form} />
    </form>
  );
}

// -- Files -------------------------------------------------------------------------------
const SEASON_NAMES: Record<string, string> = {
  root: "season01-poster.jpg in the show folder",
  root_plain: "Season01.jpg in the show folder",
  folder: "Season01.jpg in the season folder",
};

export function FilesSection({ view }: { view: View }) {
  const form = useSettingsForm(view.values);
  const now = view.naming_detected;
  const movieNow = now.movie ? ` (${now.movie === "file" ? "video file name" : `${now.movie}.jpg`})` : "";
  const showNow = now.show ? ` (${now.show}.jpg)` : "";
  const seasonNow = now.season ? ` (${SEASON_NAMES[now.season] ?? now.season})` : "";
  return (
    <SettingsForm form={form}>
      <SettingsSection title="File names">
        <SelectRow
          form={form}
          name="naming_movie"
          label="Movies"
          hint="Several movies in one folder always use the video file's name"
          options={[
            { value: "auto", label: `Keep current${movieNow}` },
            { value: "poster", label: "poster.jpg" },
            { value: "file", label: "Video file name (Movie (2021).jpg)" },
          ]}
        />
        <SelectRow
          form={form}
          name="naming_show"
          label="Shows"
          options={[
            { value: "auto", label: `Keep current${showNow}` },
            { value: "poster", label: "poster.jpg" },
            { value: "show", label: "show.jpg" },
            { value: "folder", label: "folder.jpg" },
          ]}
        />
        <SelectRow
          form={form}
          name="naming_season"
          label="Seasons"
          hint="Specials: season-specials-poster.jpg. Without season folders, in the show folder."
          options={[
            { value: "auto", label: `Keep current${seasonNow}` },
            { value: "root", label: SEASON_NAMES.root },
            { value: "root_plain", label: SEASON_NAMES.root_plain },
            { value: "folder", label: SEASON_NAMES.folder },
          ]}
        />
        <CheckRow form={form} name="keep_png" label="Keep PNG as PNG" hint="Otherwise JPEG. WebP always becomes JPEG." />
      </SettingsSection>
      <SettingsSection title="Other files and Plex">
        <SelectRow
          form={form}
          name="conflicts"
          label="Conflicting poster files"
          hint="Plex may pick the wrong one otherwise. Restore them under History."
          options={[
            { value: "archive", label: "Move to archive" },
            { value: "keep", label: "Keep" },
          ]}
        />
        <CheckRow form={form} name="unlock_fields" label="Unlock posters in Plex" hint="A locked poster ignores the file in the folder." />
        <CheckRow form={form} name="verify_plex" label="Verify that Plex shows the file" hint="After writing. Otherwise it shows up under Review." />
        <SelectRow
          form={form}
          name="plex_poster_files"
          label="Keep Plex poster as file"
          hint="For titles without a file"
          options={[
            { value: "off", label: "Off" },
            { value: "movies", label: "Movies" },
            { value: "all", label: "Movies and shows" },
          ]}
        />
        <NumberField form={form} name="archive_keep" label="Archived versions per poster" hint="0 = no limit" min={0} max={100} />
      </SettingsSection>
      <BackupRows form={form} />
    </SettingsForm>
  );
}

function BackupRows({ form }: { form: Form }) {
  const { data } = useBackup();
  const run = useRunJob();
  const hint = data ? `${plural(data.files, "file", "files")}, ${fileSize(data.bytes)} in ${data.folder}` : undefined;
  return (
    <SettingsSection title="Backup">
      <CheckRow form={form} name="backup_posters" label="Back up all posters" hint={hint} />
      <div className="flex flex-wrap items-center gap-3 py-4">
        <Button size="sm" onClick={() => run(() => unwrap(api.POST("/api/backup")), "Backing up posters…")} data-action="backup">
          Back up now
        </Button>
        <Button size="sm" onClick={() => run(() => unwrap(api.POST("/api/backup/restore")), "Restoring missing posters…")} data-action="restore-backup">
          Restore missing posters
        </Button>
      </div>
    </SettingsSection>
  );
}

// -- Sources -----------------------------------------------------------------------------
function MediuxAccount() {
  const { data: account } = useMediuxAccount();
  const queryClient = useQueryClient();
  const toast = useToast();
  const connected = account?.connected ?? false;
  const waiting = Boolean(account?.pending);
  const waited = useRef(waiting);
  useEffect(() => {
    // Signed in after waiting for the approval: the followed designers were read
    if (waited.current && !waiting && connected) void queryClient.invalidateQueries({ queryKey: ["settings"] });
    waited.current = waiting;
  }, [waiting, connected, queryClient]);
  const call = async (action: () => Promise<Schemas["MediuxAccount"]>) => {
    try {
      queryClient.setQueryData(["mediux-account"], await action());
    } catch (error) {
      toast.show(errorText(error), { kind: "error" });
    }
  };
  const signIn = () => call(() => unwrap(api.POST("/api/mediux/account/sign-in")));
  const signOut = () => call(() => unwrap(api.DELETE("/api/mediux/account")));
  if (!account) return null;
  const pending = account.pending;
  const link = pending ? safeHttpUrl(pending.verification_uri_complete) ?? safeHttpUrl(pending.verification_uri) : null;
  return (
    <Row label="Account" hint="For the designers you follow and hide">
      <div className="flex flex-wrap items-center gap-3" data-mediux-account={pending ? "pending" : connected ? "connected" : "signed-out"}>
        {pending ? (
          <>
            <span>
              Enter <code className="rounded bg-gray-800 px-1.5 py-0.5 font-mono text-base text-white" data-user-code>{pending.user_code}</code> at{" "}
              {link ? (
                <a href={link} target="_blank" rel="noopener noreferrer" className="text-indigo-300 hover:underline">
                  {pending.verification_uri.replace(/^https?:\/\//, "")}
                </a>
              ) : (
                <span>{pending.verification_uri}</span>
              )}
            </span>
            <Button size="sm" onClick={signOut} data-action="mediux-cancel">
              Cancel
            </Button>
          </>
        ) : connected ? (
          <>
            <span>Signed in as {account.username}</span>
            <Button size="sm" onClick={signOut} data-action="mediux-sign-out">
              Sign out
            </Button>
          </>
        ) : (
          <>
            {account.needs_reconnect && <span className="text-yellow-300">MediUX ended the sign-in</span>}
            <Button size="sm" onClick={signIn} data-action="mediux-sign-in">
              {account.needs_reconnect ? "Sign in again" : "Sign in to MediUX"}
            </Button>
          </>
        )}
        {!pending && account.error && <span className="text-red-300">{account.error}</span>}
      </div>
    </Row>
  );
}

export function SourcesSection({ view }: { view: View }) {
  const form = useSettingsForm(view.values);
  return (
    <SettingsForm form={form}>
      <ServiceSection form={form} service="mediux" title="MediUX">
        <SelectRow
          form={form}
          name="mediux_quality"
          label="Image quality"
          options={[
            { value: "original", label: "Designer's original" },
            { value: "optimized", label: "Optimized (smaller JPEGs)" },
          ]}
        />
        <MediuxAccount />
        <TestButton what="mediux" label="Test connection" body={() => ({})} />
      </ServiceSection>
      <ServiceSection form={form} service="tpdb" title="ThePosterDB" description="Downloads require an account.">
        <TextField form={form} name="tpdb_email" label="Email or username" />
        <SecretField form={form} name="tpdb_password" label="Password" autoComplete="new-password" />
        <NumberField form={form} name="tpdb_delay" label="Delay between page loads" hint="Seconds" min={0} max={10} step={0.25} />
        <NumberField form={form} name="tpdb_pages" label="Pages per title" hint="24 posters per page" min={1} max={10} />
        <TestButton what="tpdb" label="Test sign-in" body={() => ({})} />
      </ServiceSection>
      <ServiceSection form={form} service="tmdb" title="TMDB" description="Needed for lists and flows. Also single posters and the show status.">
        <SecretField form={form} name="tmdb_key" label="API key" hint="v3 key or v4 read token" />
        <TextField form={form} name="tmdb_languages" label="Languages" hint="In order of preference, null = textless" />
        <TestButton what="tmdb" label="Check key" resetKey={String(form.get("tmdb_key") ?? "")} body={() => ({ value: typed(form, "tmdb_key") })} />
      </ServiceSection>
      <ServiceSection form={form} service="fanart" title="fanart.tv" description="Single posters.">
        <SecretField form={form} name="fanart_key" label="API key" hint="Project key" />
        <SecretField form={form} name="fanart_client_key" label="Personal key" hint="Optional, faster access to new images" />
        <TestButton what="fanart" label="Check key" resetKey={String(form.get("fanart_key") ?? "")} body={() => ({ value: typed(form, "fanart_key") })} />
      </ServiceSection>
      <ServiceSection form={form} service="tvmaze" title="TVmaze" description="Single show posters and the show status. No key needed." />
      <ServiceSection form={form} service="flaresolverr" title="FlareSolverr" description="For Cloudflare checks on ThePosterDB, FlixPatrol and Letterboxd.">
        <TextField form={form} name="flaresolverr_url" label="Address" hint="How this container reaches it, with port" placeholder="http://flaresolverr:8191" type="url" />
        <TestButton what="flaresolverr" label="Test connection" resetKey={String(form.get("flaresolverr_url") ?? "")} body={() => ({ value: (form.get("flaresolverr_url") as string) || null })} />
      </ServiceSection>
      <SettingsSection title="Links">
        <CheckRow form={form} name="allow_private_urls" label="Allow local image links" hint="Links to addresses in your local network" />
      </SettingsSection>
    </SettingsForm>
  );
}

// -- Lists ---------------------------------------------------------------------------------
export function ListsSection({ view }: { view: View }) {
  const form = useSettingsForm(view.values);
  return (
    <SettingsForm form={form}>
      <ServiceSection form={form} service="mdblist" title="MDBList" description="Ratings for list titles and the rating overlay, and MDBList lists.">
        <SecretField form={form} name="mdblist_key" label="API key" hint="mdblist.com › Preferences" />
        <TestButton what="mdblist" label="Check key" resetKey={String(form.get("mdblist_key") ?? "")} body={() => ({ value: typed(form, "mdblist_key") })} />
      </ServiceSection>
      <ServiceSection form={form} service="trakt" title="Trakt">
        <SecretField form={form} name="trakt_client_id" label="Client ID" hint="trakt.tv › Settings › Your API Apps" />
        <TestButton what="trakt" label="Check client ID" resetKey={String(form.get("trakt_client_id") ?? "")} body={() => ({ value: typed(form, "trakt_client_id") })} />
      </ServiceSection>
      <ServiceSection form={form} service="flixpatrol" title="FlixPatrol">
        <NumberField form={form} name="flixpatrol_delay" label="Delay between page loads" hint="Seconds" min={0} max={10} step={0.25} />
      </ServiceSection>
      <ServiceSection form={form} service="imdb" title="IMDb" />
      <ServiceSection form={form} service="letterboxd" title="Letterboxd">
        <NumberField form={form} name="letterboxd_delay" label="Delay between page loads" hint="Seconds" min={0} max={10} step={0.25} />
      </ServiceSection>
      <SettingsSection title="Matching">
        <NumberField form={form} name="ratings_days" label="Refresh ratings after" hint="Days" min={1} max={90} />
        <NumberField form={form} name="runs_keep_days" label="Keep previews and flow runs" hint="Days. The last run of each list and flow is kept." min={1} max={365} />
      </SettingsSection>
    </SettingsForm>
  );
}

// -- Services --------------------------------------------------------------------------------
function ArrSettings({ form, service, label, port }: { form: ReturnType<typeof useSettingsForm>; service: "radarr" | "sonarr"; label: string; port: number }) {
  return (
    <ServiceSection form={form} service={service} title={label}>
      <TextField form={form} name={`${service}_url`} label="Address" hint="How this container reaches it, with port" placeholder={`http://192.168.1.10:${port}`} type="url" />
      <SecretField form={form} name={`${service}_key`} urlKey={`${service}_url`} label="API key" hint={`${label} › Settings › General`} />
      <TextField form={form} name={`${service}_external_url`} label="Address for links" hint="Optional, if the browser uses another address" placeholder={`https://${service}.example.com`} type="url" />
      <TestButton what={service} label="Test connection" resetKey={`${String(form.get(`${service}_url`) ?? "")}\0${String(form.get(`${service}_key`) ?? "")}`} body={() => ({ value: typed(form, `${service}_key`), extra: (form.get(`${service}_url`) as string) || null })} />
    </ServiceSection>
  );
}

export function ServicesSection({ view }: { view: View }) {
  const form = useSettingsForm(view.values);
  return (
    <SettingsForm form={form}>
      <ArrSettings form={form} service="radarr" label="Radarr" port={7878} />
      <ArrSettings form={form} service="sonarr" label="Sonarr" port={8989} />
      <SettingsSection title="New titles from flows">
        <NumberField form={form} name="arr_min_free_gb" label="Minimum free space" hint="GB in the root folder, 0 = no minimum" min={0} max={100000} />
        <NumberField form={form} name="arr_daily_limit" label="Max new titles per day" hint="All flows together, 0 = no limit" min={0} max={10000} />
      </SettingsSection>
      <ServiceSection form={form} service="tautulli" title="Tautulli">
        <TextField form={form} name="tautulli_url" label="Address" hint="How this container reaches it, with port" placeholder="http://192.168.1.10:8181" type="url" />
        <SecretField form={form} name="tautulli_key" urlKey="tautulli_url" label="API key" hint="Tautulli › Settings › Web Interface" />
        <TestButton what="tautulli" label="Test connection" resetKey={`${String(form.get("tautulli_url") ?? "")}\0${String(form.get("tautulli_key") ?? "")}`} body={() => ({ value: typed(form, "tautulli_key"), extra: (form.get("tautulli_url") as string) || null })} />
      </ServiceSection>
      <ServiceSection form={form} service="tracearr" title="Tracearr">
        <TextField form={form} name="tracearr_url" label="Address" hint="How this container reaches it, with port" placeholder="http://192.168.1.10:3000" type="url" />
        <SecretField form={form} name="tracearr_key" urlKey="tracearr_url" label="API key" hint="Tracearr › Settings › Data & API › API" />
        <TestButton what="tracearr" label="Test connection" resetKey={`${String(form.get("tracearr_url") ?? "")}\0${String(form.get("tracearr_key") ?? "")}`} body={() => ({ value: typed(form, "tracearr_key"), extra: (form.get("tracearr_url") as string) || null })} />
      </ServiceSection>
      <SettingsSection title="Collections">
        <NumberField form={form} name="queue_days" label="Keep titles queued for" hint="Days, 0 = no limit" min={0} max={3650} />
        <CheckRow form={form} name="franchise_posters" label="Franchise posters" hint="For the movie series Plex collects itself" />
        <TextField form={form} name="franchise_label" label="Label below the divider" hint={`Empty: ${view.franchise_label}, the word Plex adds to the names`} placeholder={view.franchise_label} />
      </SettingsSection>
    </SettingsForm>
  );
}

// -- Automation ------------------------------------------------------------------------------
function Designers({ form, view }: { form: Form; view: View }) {
  const follows = view.follows;
  const { data: account } = useMediuxAccount();
  const queryClient = useQueryClient();
  const toast = useToast();
  const reload = async () => {
    try {
      const read = await unwrap(api.POST("/api/mediux/follows/refresh"));
      queryClient.setQueryData(["settings"], (old: View | undefined) => (old ? { ...old, follows: read } : old));
    } catch (error) {
      toast.show(errorText(error), { kind: "error" });
    }
  };
  const designers = form.get("designers") as Designer[];
  const update = (list: Designer[]) => form.set("designers", list);
  const move = (index: number, by: number) => {
    const target = index + by;
    if (target < 0 || target >= designers.length) return;
    const list = [...designers];
    [list[index], list[target]] = [list[target], list[index]];
    update(list);
  };
  return (
    <SettingsSection title="Preferred designers" description="Higher in the list takes priority.">
      <div className="space-y-2 py-4" data-repeat="designers">
        {designers.map((designer, index) => (
          <div key={index} className="designer flex flex-wrap gap-2 sm:flex-nowrap">
            <select
              className="field-input sm:max-w-44"
              aria-label="Source"
              value={designer.source}
              onChange={(event) => update(designers.map((d, i) => (i === index ? { ...d, source: event.target.value as Designer["source"] } : d)))}
            >
              <option value="any">Both sources</option>
              <option value="mediux">MediUX</option>
              <option value="tpdb">ThePosterDB</option>
            </select>
            <input
              className="field-input"
              aria-label="Username"
              placeholder="Username"
              data-k="name"
              value={designer.name}
              onChange={(event) => update(designers.map((d, i) => (i === index ? { ...d, name: event.target.value } : d)))}
            />
            <div className="flex gap-1">
              <Button size="sm" variant="ghost" aria-label="Move up" disabled={index === 0} onClick={() => move(index, -1)}>
                <ArrowUpIcon className="h-4 w-4" />
              </Button>
              <Button size="sm" variant="ghost" aria-label="Move down" disabled={index === designers.length - 1} onClick={() => move(index, 1)}>
                <ArrowDownIcon className="h-4 w-4" />
              </Button>
              <Button size="sm" variant="ghost" aria-label="Remove" onClick={() => update(designers.filter((_, i) => i !== index))}>
                <TrashIcon className="h-4 w-4" />
              </Button>
            </div>
          </div>
        ))}
        <Button size="sm" onClick={() => update([...designers, { source: "any", name: "" }])} data-action="add-designer">
          Add designer
        </Button>
      </div>
      {view.values.mediux_enabled && (follows.follow.length > 0 || follows.hide.length > 0 || account?.connected) && (
        <>
          <CheckRow form={form} name="use_mediux_follows" label="Include designers I follow on MediUX" hint="Ranked after the list above. Hidden designers are excluded." />
          <div className="flex flex-wrap items-center gap-3 py-4">
            <p className="text-sm text-gray-400" data-follows>
              {follows.follow.length ? `You follow ${follows.follow.join(", ")}.` : "You follow nobody on MediUX."}
              {follows.hide.length ? ` Hidden: ${follows.hide.join(", ")}.` : ""}
              {follows.at ? ` As of ${new Date(follows.at * 1000).toLocaleDateString()}.` : ""}
            </p>
            {account?.connected && (
              <Button size="sm" onClick={reload} data-action="reload-follows">
                Reload from MediUX
              </Button>
            )}
          </div>
        </>
      )}
    </SettingsSection>
  );
}

export function AutomationSection({ view }: { view: View }) {
  const form = useSettingsForm(view.values);
  const order = (form.get("source_order") as string[]).join(",");
  return (
    <SettingsForm form={form}>
      <SettingsSection title="Automation">
        <CheckRow
          form={form}
          name="automation"
          label="Write posters automatically"
          hint="New titles, new seasons and set updates. When off, only manual changes are written."
        />
      </SettingsSection>
      <SettingsSection title="New titles">
        <CheckRow form={form} name="auto_new" label="Apply sets for new titles" hint="Preferred designers only, others go to Review" />
        <CheckRow form={form} name="auto_require_complete" label="Shows only with complete sets" hint="Show poster and every season in Plex" />
        <CheckRow form={form} name="auto_count_specials" label="Include specials" />
        <CheckRow form={form} name="auto_collection_consistency" label="Same set for all movies in a collection" hint="New movies follow the set of the others" />
        <Row label="On a tie, prefer" htmlFor="f-source_order">
          <select id="f-source_order" className="field-input" value={order} onChange={(event) => form.set("source_order", event.target.value.split(","))}>
            <option value="mediux,tpdb">MediUX, then ThePosterDB</option>
            <option value="tpdb,mediux">ThePosterDB, then MediUX</option>
          </select>
        </Row>
      </SettingsSection>
      <Designers form={form} view={view} />
      <SettingsSection title="Schedule">
        <PollRow form={form} />
        <NumberField form={form} name="folder_check_hours" label="Check all folders every" hint="Hours, 0 = off. Reads the disks." min={0} max={720} />
        <NumberField form={form} name="set_check_hours" label="Check linked sets every" hint="Hours" min={1} max={720} />
        <NumberField form={form} name="wait_max_days" label="Keep pending for" hint="Days, 0 = no limit" min={0} max={3650} />
        <SelectRow
          form={form}
          name="set_changes"
          label="Changes in linked sets"
          options={[
            { value: "notify", label: "Add to Review" },
            { value: "apply", label: "Apply" },
          ]}
        />
        <CheckRow form={form} name="detect_movies" label="Include movies in Match existing" />
      </SettingsSection>
    </SettingsForm>
  );
}

const POLL_CHOICES: [number, string][] = [
  [15, "15 minutes"],
  [30, "30 minutes"],
  [60, "1 hour"],
  [120, "2 hours"],
  [360, "6 hours"],
  [720, "12 hours"],
  [1440, "24 hours"],
];

function PollRow({ form }: { form: Form }) {
  const value = Number(form.get("poll_minutes"));
  const choices = POLL_CHOICES.some(([minutes]) => minutes === value) ? POLL_CHOICES : [...POLL_CHOICES, [value, `${value} minutes`] as [number, string]];
  return (
    <Row label="Sync with Plex every" hint="Reads folders of new or changed titles only. Webhooks sync immediately." htmlFor="f-poll_minutes">
      <select id="f-poll_minutes" className="field-input" value={value} onChange={(event) => form.set("poll_minutes", Number(event.target.value))}>
        {choices.map(([minutes, label]) => (
          <option key={minutes} value={minutes}>
            {label}
          </option>
        ))}
      </select>
    </Row>
  );
}

// -- Notifications ----------------------------------------------------------------------------
export function NotificationsSection({ view }: { view: View }) {
  const form = useSettingsForm(view.values);
  const events = form.get("discord_events") as Record<string, boolean>;
  return (
    <SettingsForm form={form}>
      <ServiceSection form={form} service="discord" title="Discord">
        <SecretField form={form} name="discord_webhook" label="Webhook URL" hint="Discord: Edit Channel › Integrations › Webhooks" />
        <TestButton what="discord" label="Send test message" resetKey={String(form.get("discord_webhook") ?? "")} body={() => ({ value: typed(form, "discord_webhook") })} />
        <Row label="Messages">
          <div className="space-y-2">
            {view.discord_events.map((option) => (
              <label key={option.key} className="flex cursor-pointer items-center gap-3">
                <input
                  type="checkbox"
                  className="h-5 w-5 accent-indigo-500"
                  checked={!!events[option.key]}
                  onChange={(event) => form.set("discord_events", { ...events, [option.key]: event.target.checked })}
                />
                <span className="text-gray-200">{option.label}</span>
              </label>
            ))}
          </div>
        </Row>
      </ServiceSection>
      <SettingsSection title="Links in messages">
        <TextField form={form} name="base_url" label="Programarr address" hint="For links in Discord messages and webhook URLs" placeholder="https://programarr.example.com" type="url" />
      </SettingsSection>
    </SettingsForm>
  );
}

// -- Webhooks -----------------------------------------------------------------------------------
function CopyLine({ value, label }: { value: string; label: string }) {
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement>(null);
  const copy = async () => {
    if (await copyText(value, inputRef.current)) {
      toast.show("Copied", { kind: "success", timeout: 2000 });
    } else {
      inputRef.current?.select();
      toast.show("Selected, press Ctrl+C to copy", { kind: "info" });
    }
  };
  return (
    <div className="flex gap-2">
      <input ref={inputRef} readOnly className="field-input font-mono text-xs" value={value} aria-label={label} onFocus={(event) => event.target.select()} />
      <Button size="sm" onClick={copy} icon={<ClipboardDocumentIcon className="h-4 w-4" />}>
        Copy
      </Button>
    </div>
  );
}

export function WebhooksSection({ view }: { view: View }) {
  const dialogs = useDialogs();
  const toast = useToast();
  const queryClient = useQueryClient();
  const renew = async () => {
    const ok = await dialogs.confirm({
      title: "New webhook token?",
      body: "The current addresses stop working. Enter the new ones in Sonarr, Radarr and Plex.",
      confirm: "New token",
      danger: true,
    });
    if (!ok) return;
    try {
      const hooks = await unwrap(api.POST("/api/settings/hook-token"));
      queryClient.setQueryData(["settings"], (old: View | undefined) => (old ? { ...old, hooks } : old));
      toast.show("New token", { kind: "success" });
    } catch (error) {
      toast.show(errorText(error), { kind: "error" });
    }
  };
  return (
    <>
      <SettingsSection
        title="Webhooks"
        description="Sync 90 seconds after an event. After a Sonarr or Radarr import, missing posters are restored from backup."
      >
        <Row label="Sonarr" hint="Settings › Connect › Webhook: On File Import, On File Upgrade, On Rename, On Series Add">
          <CopyLine value={view.hooks.sonarr} label="Webhook for Sonarr" />
        </Row>
        <Row label="Radarr" hint="Settings › Connect › Webhook: On File Import, On File Upgrade, On Rename">
          <CopyLine value={view.hooks.radarr} label="Webhook for Radarr" />
        </Row>
        <Row label="Plex" hint="Settings › Webhooks, needs Plex Pass">
          <CopyLine value={view.hooks.plex} label="Webhook for Plex" />
        </Row>
        <p className="py-4 text-xs text-gray-500">Behind an authenticating proxy such as Pangolin SSO, exclude /api/hooks/ from sign-in. The token protects the webhooks.</p>
        <div className="pb-4">
          <Button size="sm" onClick={renew} data-action="new-hook-token">
            New token
          </Button>
        </div>
      </SettingsSection>
      <SettingsSection title="API">
        <p className="py-4 text-sm text-gray-400">
          Documentation at{" "}
          <a href="/api/docs" className="text-indigo-300 hover:text-indigo-200">
            /api/docs
          </a>
        </p>
      </SettingsSection>
    </>
  );
}

// -- About ----------------------------------------------------------------------------------------
export function AboutSection({ view }: { view: View }) {
  const run = useRunJob();
  return (
    <>
      <SettingsSection title="Data">
        <Row label="Data folder" hint="Back up this folder. Posters are stored in the media folders.">
          <p className="pt-2 font-mono text-xs break-all text-gray-200">{view.data_dir}</p>
        </Row>
        <Row label="Version">
          <p className="pt-2 text-gray-200">Programarr {view.version}</p>
        </Row>
      </SettingsSection>
      <SettingsSection title="Maintenance" description="After editing files outside Programarr.">
        <div className="flex flex-wrap gap-2 py-4">
          <Button onClick={() => run(() => unwrap(api.POST("/api/rescan")), "Rescanning folders…")}>Rescan all folders</Button>
          <Button onClick={() => run(() => unwrap(api.POST("/api/sync", { params: { query: { full: true } } })), "Full sync with Plex…")}>Full sync with Plex</Button>
        </div>
      </SettingsSection>
      <p className="mt-8 text-xs text-gray-500">
        Licensed under GPL-3.0. <Link to="/logs" className="hover:text-gray-300">Logs</Link>
      </p>
    </>
  );
}
