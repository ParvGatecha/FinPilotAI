"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  KeyRound,
  Mail,
  MessageSquare,
  PlugZap,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ActionLinkButton,
  PageHeader,
  StatCard,
  StatePanel,
} from "@/components/ui/dashboard-primitives";
import { type DataColumn, DataTable } from "@/components/ui/data-table";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  ApiError,
  apiFetch,
  type EmailMailboxConfigRecord,
  type EmailMailboxSyncResult,
  type IngestionChannelItem,
  type TallyConnectionItem,
  type TallyIntegrationLogItem,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const connectionSchema = z.object({
  name: z.string().trim().min(2, "Connector name must be at least 2 characters").max(200),
  tally_company_name: z.string().trim().max(250).optional(),
});

const channelSchema = z.object({
  channel_type: z.enum(["email", "whatsapp_business"]),
  endpoint_address: z.string().trim().min(3, "Enter a valid inbox address or WhatsApp number"),
  enabled: z.boolean(),
});

export function IntegrationsWorkspace() {
  const queryClient = useQueryClient();
  const { accessToken, activeOrganizationId } = useAuth();
  const [selectedConnectionId, setSelectedConnectionId] = useState<string | null>(null);
  const [issuedToken, setIssuedToken] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [gmailEmail, setGmailEmail] = useState("");
  const [gmailAppPassword, setGmailAppPassword] = useState("");
  const [imapHost, setImapHost] = useState("imap.gmail.com");
  const [imapPort, setImapPort] = useState("993");
  const [mailboxFolder, setMailboxFolder] = useState("INBOX");
  const [allowedSendersText, setAllowedSendersText] = useState("");
  const [subjectFilter, setSubjectFilter] = useState("");
  const [mailboxEnabled, setMailboxEnabled] = useState(true);
  const [autoPollEnabled, setAutoPollEnabled] = useState(true);
  const [markAsRead, setMarkAsRead] = useState(false);

  const connForm = useForm<z.infer<typeof connectionSchema>>({
    resolver: zodResolver(connectionSchema),
    defaultValues: { name: "Primary Tally Prime Agent", tally_company_name: "" },
  });

  const channelForm = useForm<z.infer<typeof channelSchema>>({
    resolver: zodResolver(channelSchema),
    defaultValues: { channel_type: "email", endpoint_address: "ap@company.in", enabled: true },
  });

  const connectionsQuery = useQuery({
    queryKey: ["tally-connections", activeOrganizationId],
    queryFn: () =>
      apiFetch<TallyConnectionItem[]>("/api/v1/integrations/tally/connections", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const channelsQuery = useQuery({
    queryKey: ["ingestion-channels", activeOrganizationId],
    queryFn: () =>
      apiFetch<IngestionChannelItem[]>("/api/v1/accounting/automation/channels", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  const mailboxQuery = useQuery({
    queryKey: ["email-mailbox", activeOrganizationId],
    queryFn: () =>
      apiFetch<EmailMailboxConfigRecord | null>("/api/v1/accounting/automation/email-mailbox", {
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    enabled: Boolean(accessToken && activeOrganizationId),
  });

  useEffect(() => {
    const cfg = mailboxQuery.data;
    if (!cfg) return;
    setGmailEmail(cfg.email_address);
    setImapHost(cfg.imap_host);
    setImapPort(String(cfg.imap_port));
    setMailboxFolder(cfg.mailbox_folder);
    setAllowedSendersText((cfg.allowed_senders ?? []).join(", "));
    setSubjectFilter(cfg.subject_filter ?? "");
    setMailboxEnabled(cfg.is_enabled);
    setAutoPollEnabled(cfg.auto_poll_enabled);
    setMarkAsRead(cfg.mark_as_read);
  }, [mailboxQuery.data]);

  const activeConnId = selectedConnectionId ?? connectionsQuery.data?.[0]?.id ?? null;

  const logsQuery = useQuery({
    queryKey: ["tally-logs", activeOrganizationId, activeConnId],
    queryFn: () =>
      apiFetch<TallyIntegrationLogItem[]>(
        `/api/v1/integrations/tally/connections/${activeConnId}/logs`,
        {
          token: accessToken,
          organizationId: activeOrganizationId,
        },
      ),
    enabled: Boolean(accessToken && activeOrganizationId && activeConnId),
  });

  const createConnMutation = useMutation({
    mutationFn: (values: z.infer<typeof connectionSchema>) =>
      apiFetch<{ connection: TallyConnectionItem; agent_token: string }>(
        "/api/v1/integrations/tally/connections",
        {
          method: "POST",
          token: accessToken,
          organizationId: activeOrganizationId,
          body: {
            name: values.name,
            tally_company_name: values.tally_company_name || null,
          },
        },
      ),
    onSuccess: async (res) => {
      setErrorMsg(null);
      setIssuedToken(res.agent_token);
      setSelectedConnectionId(res.connection.id);
      setFeedback(`Registered connector "${res.connection.name}".`);
      connForm.reset();
      await queryClient.invalidateQueries({
        queryKey: ["tally-connections", activeOrganizationId],
      });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to register Tally connector.");
    },
  });

  const syncMutation = useMutation({
    mutationFn: ({ connectionId, operation }: { connectionId: string; operation: string }) =>
      apiFetch("/api/v1/integrations/tally/sync-jobs", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: { connection_id: connectionId, operation },
      }),
    onSuccess: async () => {
      setErrorMsg(null);
      setFeedback("Tally sync job queued cleanly.");
      await queryClient.invalidateQueries({ queryKey: ["tally-logs", activeOrganizationId] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to enqueue sync job.");
    },
  });

  const deleteConnMutation = useMutation({
    mutationFn: (connectionId: string) =>
      apiFetch(`/api/v1/integrations/tally/connections/${connectionId}`, {
        method: "DELETE",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: async () => {
      setFeedback("Connector deactivated.");
      await queryClient.invalidateQueries({
        queryKey: ["tally-connections", activeOrganizationId],
      });
    },
  });

  const saveChannelMutation = useMutation({
    mutationFn: (values: z.infer<typeof channelSchema>) =>
      apiFetch<IngestionChannelItem>("/api/v1/accounting/automation/channels", {
        method: "PUT",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          channel_type: values.channel_type,
          is_enabled: values.enabled,
          inbox_address: values.channel_type === "email" ? values.endpoint_address : null,
          whatsapp_phone_number_id:
            values.channel_type === "whatsapp_business" ? values.endpoint_address : null,
          default_tally_connection_id: activeConnId,
        },
      }),
    onSuccess: async (saved) => {
      setErrorMsg(null);
      setFeedback(`${saved.channel_type.toUpperCase()} channel configuration saved.`);
      await queryClient.invalidateQueries({
        queryKey: ["ingestion-channels", activeOrganizationId],
      });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to save channel settings.");
    },
  });

  const saveMailboxMutation = useMutation({
    mutationFn: () =>
      apiFetch<EmailMailboxConfigRecord>("/api/v1/accounting/automation/email-mailbox", {
        method: "PUT",
        token: accessToken,
        organizationId: activeOrganizationId,
        body: {
          is_enabled: mailboxEnabled,
          auto_poll_enabled: autoPollEnabled,
          imap_host: imapHost.trim() || "imap.gmail.com",
          imap_port: Number(imapPort) || 993,
          email_address: gmailEmail.trim(),
          app_password: gmailAppPassword.trim() || null,
          mailbox_folder: mailboxFolder.trim() || "INBOX",
          allowed_senders: allowedSendersText
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
          subject_filter: subjectFilter.trim() || null,
          mark_as_read: markAsRead,
          default_tally_connection_id: activeConnId,
        },
      }),
    onSuccess: async (saved) => {
      setErrorMsg(null);
      setGmailAppPassword("");
      setFeedback(`Gmail auto-fetch saved for ${saved.email_address}.`);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["email-mailbox", activeOrganizationId] }),
        queryClient.invalidateQueries({ queryKey: ["ingestion-channels", activeOrganizationId] }),
      ]);
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to save Gmail settings.");
    },
  });

  const syncMailboxMutation = useMutation({
    mutationFn: () =>
      apiFetch<EmailMailboxSyncResult>("/api/v1/accounting/automation/email-mailbox/sync", {
        method: "POST",
        token: accessToken,
        organizationId: activeOrganizationId,
      }),
    onSuccess: async (res) => {
      setErrorMsg(null);
      setFeedback(
        `Gmail sync checked ${res.emails_checked} email(s): imported ${res.attachments_processed} invoice(s), skipped ${res.duplicates_skipped} duplicate(s).`,
      );
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["email-mailbox", activeOrganizationId] }),
        queryClient.invalidateQueries({ queryKey: ["trade-transactions", activeOrganizationId] }),
        queryClient.invalidateQueries({ queryKey: ["documents", activeOrganizationId] }),
      ]);
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to sync Gmail inbox.");
    },
  });

  const connections = connectionsQuery.data ?? [];
  const channels = channelsQuery.data ?? [];
  const onlineCount = connections.filter((c) => c.status === "online").length;

  const logColumns: DataColumn<TallyIntegrationLogItem>[] = [
    {
      key: "level",
      header: "Level",
      sortValue: (r) => r.level,
      render: (r) => (
        <Badge variant={r.level === "error" ? "warning" : "outline"} className="uppercase">
          {r.level}
        </Badge>
      ),
    },
    {
      key: "event_type",
      header: "Event",
      sortValue: (r) => r.event_type,
      render: (r) => <span className="font-medium text-slate-900">{r.event_type}</span>,
    },
    {
      key: "message",
      header: "Message",
      render: (r) => <span className="text-slate-600">{r.message}</span>,
    },
    {
      key: "created_at",
      header: "Timestamp",
      sortValue: (r) => r.created_at,
      render: (r) => (
        <span className="text-slate-500 tabular-nums">
          {r.created_at.slice(0, 19).replace("T", " ")}
        </span>
      ),
    },
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Integrations"
        description="Manage Tally Prime connectors, Email/WhatsApp intake channels, and bridge execution logs."
        actions={
          accessToken && activeOrganizationId ? (
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                connectionsQuery.refetch();
                channelsQuery.refetch();
                logsQuery.refetch();
              }}
            >
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
              Refresh
            </Button>
          ) : null
        }
      />

      {!accessToken || !activeOrganizationId ? (
        <StatePanel
          mode="empty"
          title="Sign in to configure integrations"
          description="Select an organization tenant to register Tally connectors and messaging channels."
          action={<ActionLinkButton href="/login" label="Sign In" />}
        />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <StatCard
              label="Tally Connectors"
              value={`${onlineCount} / ${connections.length}`}
              subtext="Online bridge agents with active heartbeat"
              icon={PlugZap}
              tone={onlineCount > 0 ? "success" : "warning"}
            />
            <StatCard
              label="Ingestion Channels"
              value={String(channels.filter((c) => c.is_enabled).length)}
              subtext="Active Email & WhatsApp document intakes"
              icon={Mail}
            />
            <StatCard
              label="Connector Events"
              value={String(logsQuery.data?.length ?? 0)}
              subtext="Telemetry events for active connector"
              icon={CheckCircle2}
            />
          </div>

          {issuedToken && (
            <Card className="border-emerald-300 bg-emerald-50/70 dark:border-emerald-800 dark:bg-emerald-950/30">
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-sm">
                  <KeyRound className="h-4 w-4 text-emerald-700" />
                  Copy Your One-Time Tally Agent Token
                </CardTitle>
                <CardDescription>
                  Store this token securely in your on-premise Tally Bridge `.env`. It is shown only
                  once.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-2">
                {activeConnId && (
                  <div className="text-xs text-emerald-900 dark:text-emerald-200">
                    Connection ID: <code className="font-semibold">{activeConnId}</code>
                  </div>
                )}
                <div className="flex items-center justify-between gap-3">
                  <code className="flex-1 overflow-x-auto rounded bg-slate-900 px-3 py-2 text-xs text-emerald-300">
                    {issuedToken}
                  </code>
                  <Button size="sm" variant="outline" onClick={() => setIssuedToken(null)}>
                    Done
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}

          {feedback && (
            <div className="rounded-lg border border-emerald-200 bg-emerald-50/80 px-4 py-2 text-xs text-emerald-800">
              {feedback}
            </div>
          )}
          {errorMsg && (
            <div className="rounded-lg border border-rose-200 bg-rose-50/80 px-4 py-2 text-xs text-rose-800">
              {errorMsg}
            </div>
          )}

          <div className="grid gap-6 lg:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle>Tally Prime Connectors</CardTitle>
                <CardDescription>
                  Register on-premise Windows Tally bridge agents and trigger master/voucher syncs
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <form
                  onSubmit={connForm.handleSubmit((v) => createConnMutation.mutate(v))}
                  className="grid gap-2 sm:grid-cols-5"
                >
                  <div className="sm:col-span-2">
                    <Label htmlFor="conn-name" className="text-xs">
                      Connector Name
                    </Label>
                    <Input id="conn-name" {...connForm.register("name")} className="mt-1" />
                    {connForm.formState.errors.name && (
                      <p className="mt-1 text-xs text-rose-600">
                        {connForm.formState.errors.name.message}
                      </p>
                    )}
                  </div>
                  <div className="sm:col-span-2">
                    <Label htmlFor="conn-company" className="text-xs">
                      Tally Company Name
                    </Label>
                    <Input
                      id="conn-company"
                      placeholder="Optional"
                      {...connForm.register("tally_company_name")}
                      className="mt-1"
                    />
                  </div>
                  <div className="flex items-end">
                    <Button
                      type="submit"
                      className="w-full"
                      disabled={createConnMutation.isPending}
                    >
                      Register
                    </Button>
                  </div>
                </form>

                <div className="space-y-2">
                  {connections.length === 0 ? (
                    <p className="rounded-lg border border-dashed border-slate-200 p-4 text-center text-xs text-slate-500">
                      No Tally connectors registered yet.
                    </p>
                  ) : (
                    connections.map((conn) => (
                      <div
                        key={conn.id}
                        className={`flex flex-col justify-between gap-3 rounded-lg border p-3 text-xs sm:flex-row sm:items-center ${
                          conn.id === activeConnId
                            ? "border-indigo-300 bg-indigo-50/40 dark:border-indigo-800 dark:bg-indigo-950/20"
                            : "border-slate-200"
                        }`}
                      >
                        <button
                          type="button"
                          onClick={() => setSelectedConnectionId(conn.id)}
                          className="text-left"
                        >
                          <div className="flex items-center gap-2">
                            <span className="font-semibold text-slate-900">{conn.name}</span>
                            <Badge variant={conn.status === "online" ? "success" : "outline"}>
                              {conn.status}
                            </Badge>
                          </div>
                          <p className="mt-1 text-[11px] text-slate-500">
                            Company: {conn.tally_company_name ?? "Any"} · ID: {conn.id}
                          </p>
                        </button>
                        <div className="flex flex-wrap gap-1.5">
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() =>
                              syncMutation.mutate({
                                connectionId: conn.id,
                                operation: "fetch_chart_of_accounts",
                              })
                            }
                          >
                            Sync Masters
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() =>
                              syncMutation.mutate({
                                connectionId: conn.id,
                                operation: "fetch_sales_vouchers",
                              })
                            }
                          >
                            Sync Sales
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => deleteConnMutation.mutate(conn.id)}
                          >
                            <Trash2 className="h-3.5 w-3.5 text-rose-600" />
                          </Button>
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>Document Ingestion Channels</CardTitle>
                <CardDescription>
                  Configure authorized Email & WhatsApp Business webhook endpoints
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <form
                  onSubmit={channelForm.handleSubmit((v) => saveChannelMutation.mutate(v))}
                  className="space-y-3"
                >
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <Label htmlFor="ch-type" className="text-xs">
                        Channel
                      </Label>
                      <select
                        id="ch-type"
                        {...channelForm.register("channel_type")}
                        className="mt-1 h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-sm"
                      >
                        <option value="email">Email (Webhook)</option>
                        <option value="whatsapp_business">WhatsApp Business</option>
                      </select>
                    </div>
                    <div>
                      <Label htmlFor="ch-addr" className="text-xs">
                        Inbox / Phone Number
                      </Label>
                      <Input
                        id="ch-addr"
                        {...channelForm.register("endpoint_address")}
                        className="mt-1"
                      />
                      {channelForm.formState.errors.endpoint_address && (
                        <p className="mt-1 text-xs text-rose-600">
                          {channelForm.formState.errors.endpoint_address.message}
                        </p>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center justify-between">
                    <label className="flex items-center gap-2 text-xs text-slate-700">
                      <input type="checkbox" {...channelForm.register("enabled")} />
                      Enable automatic document intake
                    </label>
                    <Button type="submit" size="sm" disabled={saveChannelMutation.isPending}>
                      Save Channel
                    </Button>
                  </div>
                </form>

                <div className="space-y-2 border-t border-slate-100 pt-3">
                  {channels.length === 0 ? (
                    <p className="text-xs text-slate-500">No intake channels saved yet.</p>
                  ) : (
                    channels.map((ch) => (
                      <div
                        key={ch.id}
                        className="flex items-center justify-between rounded-lg border border-slate-200 px-3 py-2 text-xs"
                      >
                        <div className="flex items-center gap-2">
                          {ch.channel_type === "whatsapp_business" ? (
                            <MessageSquare className="h-4 w-4 text-emerald-600" />
                          ) : (
                            <Mail className="h-4 w-4 text-indigo-600" />
                          )}
                          <div>
                            <p className="font-medium text-slate-900 capitalize">
                              {ch.channel_type.replace("_", " ")}
                            </p>
                            <p className="text-[11px] text-slate-500">
                              {ch.inbox_address ?? ch.whatsapp_phone_number_id ?? "Not configured"}
                            </p>
                          </div>
                        </div>
                        <Badge variant={ch.is_enabled ? "success" : "outline"}>
                          {ch.is_enabled ? "Enabled" : "Disabled"}
                        </Badge>
                      </div>
                    ))
                  )}
                </div>
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <CardTitle className="flex items-center gap-2">
                    <Mail className="h-4 w-4 text-indigo-600" />
                    Gmail / IMAP Auto-Fetch &amp; Invoice Processing
                  </CardTitle>
                  <CardDescription>
                    Connect your Gmail inbox via App Password. FinPilot polls every 30s, extracts
                    PDF/image invoices, classifies Sales vs. Purchase, matches Tally ledgers, and
                    creates approval drafts automatically.
                  </CardDescription>
                </div>
                <div className="flex items-center gap-2">
                  {mailboxQuery.data ? (
                    <Badge
                      variant={
                        mailboxQuery.data.last_sync_status === "ok"
                          ? "success"
                          : mailboxQuery.data.last_sync_status === "error"
                            ? "warning"
                            : "outline"
                      }
                    >
                      {mailboxQuery.data.last_sync_status === "ok"
                        ? `Last Sync OK (${mailboxQuery.data.last_sync_count} imported)`
                        : mailboxQuery.data.last_sync_status === "error"
                          ? "Sync Error"
                          : "Connected"}
                    </Badge>
                  ) : null}
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={!mailboxQuery.data || syncMailboxMutation.isPending}
                    onClick={() => syncMailboxMutation.mutate()}
                  >
                    <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                    {syncMailboxMutation.isPending ? "Syncing Gmail..." : "Sync Gmail Now"}
                  </Button>
                </div>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              {mailboxQuery.data?.last_sync_error ? (
                <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                  <strong>Last sync error:</strong> {mailboxQuery.data.last_sync_error}
                </div>
              ) : null}

              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  saveMailboxMutation.mutate();
                }}
                className="space-y-3"
              >
                <div className="grid gap-3 md:grid-cols-4">
                  <div className="md:col-span-2">
                    <Label htmlFor="gmail-email" className="text-xs">
                      Gmail Address
                    </Label>
                    <Input
                      id="gmail-email"
                      type="email"
                      value={gmailEmail}
                      onChange={(e) => setGmailEmail(e.target.value)}
                      placeholder="youraccounts@gmail.com"
                      required
                      className="mt-1"
                    />
                  </div>
                  <div className="md:col-span-2">
                    <Label htmlFor="gmail-app-pw" className="text-xs">
                      Google App Password
                    </Label>
                    <Input
                      id="gmail-app-pw"
                      type="password"
                      value={gmailAppPassword}
                      onChange={(e) => setGmailAppPassword(e.target.value)}
                      placeholder={
                        mailboxQuery.data?.has_app_password
                          ? "Saved (leave blank to keep current)"
                          : "16-char Google App Password"
                      }
                      className="mt-1"
                    />
                  </div>
                  <div>
                    <Label htmlFor="imap-host" className="text-xs">
                      IMAP Host
                    </Label>
                    <Input
                      id="imap-host"
                      value={imapHost}
                      onChange={(e) => setImapHost(e.target.value)}
                      className="mt-1"
                    />
                  </div>
                  <div>
                    <Label htmlFor="imap-port" className="text-xs">
                      IMAP Port (SSL)
                    </Label>
                    <Input
                      id="imap-port"
                      type="number"
                      value={imapPort}
                      onChange={(e) => setImapPort(e.target.value)}
                      className="mt-1"
                    />
                  </div>
                  <div>
                    <Label htmlFor="imap-folder" className="text-xs">
                      Mailbox Folder
                    </Label>
                    <Input
                      id="imap-folder"
                      value={mailboxFolder}
                      onChange={(e) => setMailboxFolder(e.target.value)}
                      className="mt-1"
                    />
                  </div>
                  <div>
                    <Label htmlFor="subject-filter" className="text-xs">
                      Subject Keyword (optional)
                    </Label>
                    <Input
                      id="subject-filter"
                      value={subjectFilter}
                      onChange={(e) => setSubjectFilter(e.target.value)}
                      placeholder="Blank = all with attachments"
                      className="mt-1"
                    />
                  </div>
                </div>

                <div>
                  <Label htmlFor="allowed-senders" className="text-xs">
                    Allowed Sender Emails / Domains (comma-separated, optional)
                  </Label>
                  <Input
                    id="allowed-senders"
                    value={allowedSendersText}
                    onChange={(e) => setAllowedSendersText(e.target.value)}
                    placeholder="e.g. billing@vendor.com, @acmecorp.in (leave blank to accept all)"
                    className="mt-1"
                  />
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                  <div className="flex flex-wrap gap-4 text-xs text-slate-700">
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={mailboxEnabled}
                        onChange={(e) => setMailboxEnabled(e.target.checked)}
                      />
                      Enable Gmail intake
                    </label>
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={autoPollEnabled}
                        onChange={(e) => setAutoPollEnabled(e.target.checked)}
                      />
                      Auto-poll every 30s
                    </label>
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={markAsRead}
                        onChange={(e) => setMarkAsRead(e.target.checked)}
                      />
                      Mark fetched emails as Read
                    </label>
                  </div>
                  <Button type="submit" size="sm" disabled={saveMailboxMutation.isPending}>
                    {saveMailboxMutation.isPending ? "Saving..." : "Save & Enable Gmail"}
                  </Button>
                </div>
              </form>

              <div className="rounded-md border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
                <p className="font-semibold text-slate-800">How to get a Gmail App Password:</p>
                <ol className="mt-1 list-inside list-decimal space-y-0.5">
                  <li>
                    Open your Google Account → <strong>Security</strong> and turn on{" "}
                    <strong>2-Step Verification</strong>.
                  </li>
                  <li>
                    Go to <strong>App passwords</strong> (search &ldquo;App passwords&rdquo; in
                    Google Account), choose app name <em>FinPilot</em>, and click{" "}
                    <strong>Create</strong>.
                  </li>
                  <li>
                    Paste the 16-character password above, click{" "}
                    <strong>Save &amp; Enable Gmail</strong>, and then click{" "}
                    <strong>Sync Gmail Now</strong> (or wait ~30s for automatic sync).
                  </li>
                </ol>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Connector Sync Logs</CardTitle>
              <CardDescription>
                Live event history for{" "}
                {connections.find((c) => c.id === activeConnId)?.name ?? "selected connector"}
              </CardDescription>
            </CardHeader>
            <CardContent>
              <DataTable
                data={logsQuery.data ?? []}
                columns={logColumns}
                rowKey={(r) => r.id}
                searchValue={(r) => `${r.event_type} ${r.message} ${r.level}`}
                searchPlaceholder="Filter sync events..."
                filterValue={(r) => r.level}
                filterOptions={[
                  { label: "Info", value: "info" },
                  { label: "Warning", value: "warning" },
                  { label: "Error", value: "error" },
                ]}
                defaultSortKey="created_at"
                isLoading={logsQuery.isLoading}
                emptyTitle="No connector logs yet"
                emptyDescription="Heartbeat check-ins, master syncs, and voucher posting logs appear here."
              />
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
