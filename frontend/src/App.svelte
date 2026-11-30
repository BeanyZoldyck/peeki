<script lang="ts">
  import { onMount, tick } from "svelte";
  import Icon from "./Icon.svelte";
  import Mascot from "./Mascot.svelte";
  import Companion from "./Companion.svelte";
  import Modal from "./Modal.svelte";
  import {
    api,
    post,
    companionImage,
    mascotImage,
    snapshotImage,
    sensorSummary,
    ApiError,
  } from "./lib";
  import type { Dashboard, Memory, Message, Status, View, Watch } from "./lib";

  let ready = $state(false);
  let authenticated = $state(false);
  let configured = $state(true);
  let password = $state("");
  let error = $state("");
  let toast = $state("");
  let data = $state<Dashboard | null>(null);
  let view = $state<View>("Today");
  let mobileMenu = $state(false);
  let busy = $state(false);
  let draft = $state("");
  let messages = $state<Message[]>([]);
  let watchDialog = $state(false);
  let watchDraft = $state("");
  let savingWatch = $state(false);
  let settingsOpen = $state(false);
  let query = $state("");
  let startDate = $state("");
  let endDate = $state("");
  let memories = $state<Memory[]>([]);
  let searching = $state(false);
  let selectedMemory = $state<Memory | null>(null);
  let showReticle = $state(false);
  let feedVersion = $state(0);
  let chatInput = $state<HTMLInputElement>();
  let chatBody = $state<HTMLDivElement>();
  let pendingRequest: { text: string; id: string } | null = null;
  let eventSource: EventSource | undefined;
  let lastRevision = -1;
  let toastTimer: ReturnType<typeof setTimeout>;
  const nav: { name: View; icon: string }[] = [
    { name: "Today", icon: "home" },
    { name: "Live view", icon: "scan" },
    { name: "Monitors", icon: "eye" },
    { name: "Memories", icon: "book" },
    { name: "Messages", icon: "chat" },
  ];
  const status = $derived(data?.status);
  const activeWatches = $derived(data?.watches.filter((w) => w.enabled) ?? []);
  const mascotState = $derived(
    busy
      ? draft.toLowerCase().includes("happen")
        ? "recalling"
        : "thinking"
      : (status?.state ?? "idle"),
  );
  const greeting =
    new Date().getHours() < 12
      ? "Good morning"
      : new Date().getHours() < 18
        ? "Good afternoon"
        : "Good evening";
  const formatTime = (value: string) =>
    new Date(value).toLocaleTimeString([], {
      hour: "numeric",
      minute: "2-digit",
      timeZone: status?.timezone,
    });
  const formatDate = (value: string) =>
    new Date(value).toLocaleDateString([], {
      month: "short",
      day: "numeric",
      timeZone: status?.timezone,
    });

  function notify(message: string) {
    toast = message;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (toast = ""), 4500);
  }
  async function refresh() {
    try {
      data = await api<Dashboard>("/api/dashboard");
      if (!busy) messages = data.messages;
      lastRevision = data.status.revision;
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        eventSource?.close();
        authenticated = false;
        data = null;
      }
      error = (e as Error).message;
    }
  }
  function listen() {
    eventSource?.close();
    if (!authenticated) return;
    eventSource = new EventSource("/api/events");
    eventSource.onmessage = (event) => {
      const next: Status = JSON.parse(event.data);
      if (data) data.status = next;
      if (next.revision !== lastRevision) {
        lastRevision = next.revision;
        void refresh();
      }
    };
    eventSource.onerror = () => {
      // SSE hides the HTTP status. Check the session rather than confusing
      // an expired login with a disconnected camera or retrying 401 forever.
      const source = eventSource;
      void api<{ authenticated: boolean }>("/api/session")
        .then((session) => {
          if (source !== eventSource || session.authenticated) return;
          source?.close();
          authenticated = false;
          data = null;
          error = "Your session expired. Unlock your Peeki portal again.";
        })
        .catch(() => {});
    };
  }
  async function unlock(event: SubmitEvent) {
    event.preventDefault();
    error = "";
    try {
      await post("/api/session", { password });
      password = "";
      authenticated = true;
      await refresh();
      listen();
    } catch (e) {
      error = (e as Error).message;
    }
  }
  async function changeView(next: View) {
    view = next;
    mobileMenu = false;
    error = "";
    if (next === "Memories") await searchMemories();
    if (next === "Messages") {
      await tick();
      chatInput?.focus();
    }
  }
  async function prompt(text: string) {
    draft = text;
    await changeView("Messages");
  }
  async function send(event?: SubmitEvent) {
    event?.preventDefault();
    const text = draft.trim();
    if (!text || busy) return;
    busy = true;
    error = "";
    messages = [...messages, { role: "user", content: text }];
    if (pendingRequest?.text !== text)
      pendingRequest = { text, id: crypto.randomUUID() };
    const requestId = pendingRequest!.id;
    await tick();
    chatBody?.scrollTo({ top: chatBody.scrollHeight, behavior: "smooth" });
    try {
      const result = await post<{ reply: string }>("/api/chat", {
        text,
        request_id: requestId,
      });
      messages = [...messages, { role: "assistant", content: result.reply }];
      draft = "";
      pendingRequest = null;
    } catch (e) {
      error = (e as Error).message;
    } finally {
      busy = false;
      await refresh();
      await tick();
      chatBody?.scrollTo({ top: chatBody.scrollHeight, behavior: "smooth" });
    }
  }
  async function action(name: string, args: object) {
    return post("/api/tools", {
      name,
      arguments: args,
      request_id: crypto.randomUUID(),
    });
  }
  async function createWatch(event: SubmitEvent) {
    event.preventDefault();
    savingWatch = true;
    try {
      await action("create_watch", { instruction: watchDraft, keywords: [] });
      watchDialog = false;
      watchDraft = "";
      notify("A new little thing to look out for.");
      await refresh();
    } catch (e) {
      error = (e as Error).message;
    } finally {
      savingWatch = false;
    }
  }
  async function toggleWatch(watch: Watch) {
    try {
      await action("set_watch", {
        watch_id: watch.id,
        enabled: !watch.enabled,
      });
      await refresh();
    } catch (e) {
      error = (e as Error).message;
    }
  }
  async function toggleCamera() {
    try {
      await action("set_camera", { enabled: !status?.camera_enabled });
      await refresh();
      feedVersion++;
    } catch (e) {
      error = (e as Error).message;
    }
  }
  async function toggleSnapshots() {
    try {
      const enabled = !status?.snapshots_enabled;
      await action("set_snapshots", { enabled });
      notify(
        enabled
          ? "Peeki will keep little pictures that expire on their own."
          : "Pictures off. Every kept picture was deleted.",
      );
      await refresh();
    } catch (e) {
      error = (e as Error).message;
    }
  }
  async function callMe() {
    try {
      await action("call_owner", { reason: "The owner tapped Call my phone in the portal" });
      notify("Peeki is ringing your phone in Relay.");
    } catch (e) {
      error = (e as Error).message;
    }
  }
  async function searchMemories() {
    if (!status?.database_connected) {
      memories = [];
      return;
    }
    searching = true;
    try {
      const params = new URLSearchParams({ query });
      if (startDate) params.set("start", new Date(startDate).toISOString());
      if (endDate) params.set("end", new Date(endDate).toISOString());
      memories = await api<Memory[]>("/api/observations?" + params);
    } catch (e) {
      error = (e as Error).message;
    } finally {
      searching = false;
    }
  }
  async function saveMemory(memory: Memory) {
    try {
      await action("save_observation", { observation_id: memory.id });
      memory.saved = true;
      notify("This memory is tucked away. Text only, no clip.");
      await refresh();
    } catch (e) {
      error = (e as Error).message;
    }
  }
  async function openMemory(id: string) {
    try {
      selectedMemory = await api<Memory>("/api/observations/" + id);
    } catch (e) {
      error = (e as Error).message;
    }
  }
  onMount(() => {
    let alive = true;
    void (async () => {
      try {
        const session = await api<{
          authenticated: boolean;
          configured: boolean;
        }>("/api/session");
        if (!alive) return;
        authenticated = session.authenticated;
        configured = session.configured;
        if (authenticated) {
          await refresh();
          if (alive) listen();
        }
      } catch (e) {
        error = (e as Error).message;
      } finally {
        ready = true;
      }
    })();
    const timer = setInterval(() => {
      if (authenticated) void refresh();
    }, 15000);
    return () => {
      alive = false;
      eventSource?.close();
      clearInterval(timer);
      clearTimeout(toastTimer);
    };
  });
</script>

<svelte:head><title>{view} · Peeki — A little eye on things</title></svelte:head
>

{#if !ready}
  <main class="welcome">
    <img src={mascotImage} alt="Peeki" width="80" />
    <p>Waking up your little space…</p>
  </main>
{:else if !authenticated}
  <main class="welcome">
    <div class="login-card">
      <a class="wordmark" href="/">peeki<span>✳</span></a>
      <Mascot large />
      <div class="eyebrow">A LITTLE EYE ON THINGS</div>
      <h1>Your little space.</h1>
      <p>A camera with a curious mind.<br />And a little friend who remembers.</p>
      <form onsubmit={unlock}>
        <label for="password">Portal password</label>
        <div class="password-field">
          <Icon name="lock" size={18} /><input
            id="password"
            type="password"
            bind:value={password}
            autocomplete="current-password"
            required
            placeholder="Just between you and Peeki"
          />
        </div>
        <button class="button primary" disabled={!configured}
          >Come on in <Icon name="right" size={17} /></button
        >
      </form>
      {#if !configured}<p class="setup-note">
          One little setup step: set <code>PEEKI_PORTAL_PASSWORD</code> in
          <code>.env.local</code>, then restart the server.
        </p>{/if}
      {#if error}<p class="error" role="alert">{error}</p>{/if}
      <span class="login-footer">YOUR PEEKI. YOUR MEMORIES. ♡</span>
    </div>
  </main>
{:else}
  <div class="app-shell">
    <aside class:mobile-open={mobileMenu} class="sidebar">
      <a
        class="wordmark"
        href="/"
        onclick={(e) => {
          e.preventDefault();
          changeView("Today");
        }}><img src={mascotImage} alt="" /> peeki<span>✳</span></a
      >
      <div class="nav-label">YOUR LITTLE SPACE</div>
      <nav aria-label="Main navigation">
        {#each nav as item}
          <button
            class:active={view === item.name}
            onclick={() => changeView(item.name)}
            aria-current={view === item.name ? "page" : undefined}
            ><Icon
              name={item.icon}
              size={19}
            />{item.name}{#if item.name === "Monitors" && activeWatches.length}<span
                class="nav-count">{activeWatches.length}</span
              >{/if}</button
          >
        {/each}
      </nav>
      <div class="device-mini">
        <div class="eyebrow">
          <Icon name="camera" size={14} /> YOUR PEEKI CAM
        </div>
        <strong>{status?.device_name ?? "Living room"}</strong>
        <span class="connection" class:online={status?.connected}
          ><i></i>{status?.connected
            ? status.camera_enabled
              ? "Online · observing"
              : "Online · resting"
            : "Waiting for Peeki"}</span
        >
        <div class="mini-rule"></div>
        <span class="subtle small"
          ><Icon name="lock" size={13} /> No clips saved</span
        >
      </div>
      <div class="sidebar-bottom">
        <button class="settings-link" onclick={() => (settingsOpen = true)}
          ><Icon name="settings" size={18} /> Settings & connection</button
        >
        <div class="person">
          <div class="person-avatar">
            {(status?.owner_name === "Your" ? "P" : status?.owner_name?.[0]) ??
              "P"}
          </div>
          <div>
            <strong
              >{status?.owner_name === "Your"
                ? "Peeki’s person"
                : status?.owner_name}</strong
            ><small>Your real-world buddy</small>
          </div>
          <Icon name="heart" size={16} />
        </div>
      </div>
    </aside>

    <main class="main-content">
      <header class="topbar">
        <div class="heading-row">
          <button
            class="icon-button mobile-toggle"
            aria-label="Toggle navigation"
            onclick={() => (mobileMenu = !mobileMenu)}
            ><Icon name="menu" /></button
          >
          <div>
            <h1>
              {view === "Today"
                ? greeting +
                  (status?.owner_name && status.owner_name !== "Your"
                    ? ", " + status.owner_name
                    : ", Peeki’s person")
                : view === "Monitors"
                  ? "Things to look out for."
                  : view === "Memories"
                    ? "Little moments, remembered."
                    : view === "Messages"
                      ? "A little back-and-forth."
                      : "Through Peeki’s eyes."}<span class="heading-flower"
                >✳</span
              >
            </h1>
            <p>
              {view === "Today"
                ? "A little window into your world. A little less to keep in your head."
                : view === "Memories"
                  ? "Search the visual logs, or ask Peeki for the short version."
                  : view === "Monitors"
                    ? "Tell Peeki what matters. Get a text when it happens."
                    : view === "Messages"
                      ? "The same curious Peeki, right here in your browser."
                      : "The real view from your ESP32-CAM. Center something to identify it."}
            </p>
          </div>
        </div>
        <div class="top-tabs">
          <button
            class:selected={view === "Today"}
            onclick={() => changeView("Today")}>Overview</button
          ><button
            class:selected={view === "Live view"}
            onclick={() => changeView("Live view")}>Live view</button
          ><button
            class:selected={view === "Memories"}
            onclick={() => changeView("Memories")}>Memories</button
          >
        </div>
      </header>

      {#if error}<div class="error-banner" role="alert">
          <Icon name="help" size={18} /><span>{error}</span><button
            class="icon-button"
            aria-label="Dismiss error"
            onclick={() => (error = "")}><Icon name="close" size={16} /></button
          >
        </div>{/if}
      {#if status && !status.database_connected}<div class="setup-banner">
          <span class="setup-icon"><Icon name="sparkles" /></span>
          <div>
            <strong>Let’s give Peeki a place to remember.</strong>
            <p>
              {status.database_error}. Add <code>NEON_DATABASE_URL</code> to
              <code>.env.local</code>, then restart the server.
            </p>
          </div>
          <button class="text-button" onclick={() => (settingsOpen = true)}
            >Setup details <Icon name="arrow" size={16} /></button
          >
        </div>{/if}

      {#if view === "Today"}
        <section class="hero">
          <div class="hero-copy">
            <span class="pill cream"
              ><span class="status-dot" class:green={status?.connected}
              ></span>{status?.device_name ?? "LIVING ROOM"} · {status?.connected
                ? "ONLINE"
                : "YOUR LITTLE COMPANION"}</span
            >
            <h2>
              A little eye<br />on <span>what matters.</span><svg
                class="underline"
                viewBox="0 0 260 15"
                aria-hidden="true"
                ><path d="M3 9Q130 -2 256 8M40 13Q160 5 228 12" /></svg
              >
            </h2>
            <p>
              Peeki notices the little things, remembers the moments,<br
                class="desktop-break"
              /> and is always just a text away.
            </p>
            <div class="hero-actions">
              <button
                class="button primary"
                onclick={() => changeView("Messages")}
                ><Icon name="chat" size={17} /> Text Peeki <Icon
                  name="arrow"
                  size={16}
                /></button
              ><span
                >Your real-world buddy. <span class="little-heart">♡</span
                ></span
              >
            </div>
          </div>
          <div class="hero-character">
            <span class="hero-sparkle spark-a">✧</span><span
              class="hero-sparkle spark-b">✳</span
            >
            <div class="floating-note">
              <Icon name="eye" size={17} />
              <div>
                <small
                  >{activeWatches.length
                    ? "KEEPING AN EYE ON"
                    : "A CURIOUS LITTLE MIND"}</small
                ><strong
                  >{activeWatches[0]?.instruction ??
                    "Your everyday little things"}</strong
                >
              </div>
            </div>
            <Mascot state={mascotState} large /><span class="mascot-label"
              ><i class:busy></i>{busy
                ? "THINKING · ONE LITTLE MOMENT"
                : status && !status.camera_enabled
                  ? "RESTING · MEMORIES SAFE & SOUND"
                  : status?.connected
                    ? "WATCHING · TAKING IT ALL IN"
                    : "IDLE · READY TO CHAT"}</span
            >
          </div>
        </section>
        <div class="reaction-strip">
          <span class="eyebrow">PEEKI’S LITTLE REACTIONS</span
          >{#each ["Idle", "Thinking", "Watching", "Recalling"] as reaction}<span
              class:current={mascotState === reaction.toLowerCase()}
              ><i class={reaction.toLowerCase()}></i>{reaction}</span
            >{/each}<small>Little expressions. Real moments.</small>
        </div>
        <section class="capabilities">
          <div class="section-heading">
            <div>
              <h2>One little camera. A whole lot of help.</h2>
              <p>Everything starts with a little curiosity.</p>
            </div>
            <button class="text-button" onclick={() => (watchDialog = true)}
              ><Icon name="plus" size={16} /> Add a monitor</button
            >
          </div>
          <div class="capability-grid">
            {#each [{ tag: "MONITOR", icon: "eye", title: "Teach a monitor", text: "Say what matters once. Peeki will let you know when it happens.", cta: "CREATE A WATCH", color: "rose" }, { tag: "REVIEW", icon: "book", title: "Ask what happened", text: "A thoughtful memory of your world, searchable in your own words.", cta: "OPEN MEMORIES", color: "lavender" }, { tag: "IDENTIFY", icon: "scan", title: "Point & identify", text: "Center something in the frame. Let your curious little buddy take a look.", cta: "TRY IDENTIFYING", color: "sage" }, { tag: "INTERACT", icon: "sparkles", title: "Make it useful", text: "Pair a little observation with a timely text, a memory, or a new watch.", cta: "TALK TO PEEKI", color: "butter" }] as card}
              <button
                class="capability-card {card.color}"
                onclick={() => {
                  if (card.tag === "MONITOR") watchDialog = true;
                  else if (card.tag === "REVIEW") changeView("Memories");
                  else if (card.tag === "IDENTIFY") {
                    showReticle = true;
                    changeView("Live view");
                  } else changeView("Messages");
                }}
                ><div class="cap-top">
                  <span class="cap-icon"
                    ><Icon name={card.icon} size={22} /></span
                  ><span class="eyebrow">{card.tag}</span>
                </div>
                <h3>{card.title}</h3>
                <p>{card.text}</p>
                <span class="cap-cta"
                  >{card.cta}<Icon name="arrow" size={14} /></span
                ></button
              >
            {/each}
          </div>
        </section>
      {/if}

      {#if view === "Today" || view === "Live view" || view === "Messages"}
        <div class="workspace-grid" class:single={view !== "Today"}>
          {#if view !== "Messages"}
            <section class="panel camera-panel">
              <div class="panel-heading">
                <div>
                  <h2>Your Peeki camera</h2>
                  <span class="eyebrow"
                    >{status?.device_name ?? "LIVING ROOM"} · CENTER TO IDENTIFY</span
                  >
                </div>
                <span class="pill" class:live={status?.connected}
                  ><i
                    class="status-dot"
                    class:green={status?.connected && status.camera_enabled}
                  ></i>{status && !status.camera_enabled
                    ? "RESTING"
                    : status?.connected
                      ? "LIVE"
                      : "OFFLINE"}</span
                >
              </div>
              <div class="camera-content">
                <div
                  class="camera-window"
                  class:asleep={status && !status.camera_enabled}
                >
                  {#if status && !status.camera_enabled}
                    <div class="camera-sleeper">
                      <Companion scene="sleeping" />
                      <span class="sleep-letters" aria-hidden="true"
                        ><i>z</i><i>z</i><i>z</i></span
                      >
                    </div>
                  {/if}
                  <div
                    class="camera-stage"
                    class:expanded={view === "Live view"}
                    class:asleep={status && !status.camera_enabled}
                  >
                    {#if status?.camera_enabled && status.frame_age_s !== null && status.frame_age_s !== undefined}
                      <img
                        class="camera-feed"
                        src={"/api/camera/stream?v=" + feedVersion}
                        alt="Live view from Peeki’s ESP32 camera"
                      />
                      {#if !status.connected}<div class="stale-overlay">
                          <Icon name="offline" /><strong
                            >Last frame · camera reconnecting</strong
                          >
                        </div>{/if}
                    {:else}<div class="camera-empty">
                        {#if status?.camera_enabled}<span
                            class="camera-empty-icon"
                            ><Icon
                              name={status?.camera_enabled ? "camera" : "pause"}
                              size={29}
                            /></span
                          >{/if}
                        <strong
                          >{status?.camera_enabled
                            ? "A little window, waiting to open."
                            : "A little rest for Peeki’s eyes."}</strong
                        >
                        <p>
                          {status?.camera_enabled
                            ? "Your camera’s view will appear here when Peeki connects."
                            : "Capture is paused. Your memories are still here."}
                        </p>
                        <span class="pill">ESP32-CAM · WI-FI</span>
                      </div>{/if}
                    <span class="feed-label"
                      ><span
                        class="status-dot"
                        class:green={status?.connected && status.camera_enabled}
                      ></span>{status && !status.camera_enabled
                        ? "PEEKI’S NAP SPOT"
                        : "PEEKI’S VIEW"}</span
                    >
                    {#if showReticle && status?.camera_enabled}<div
                        class="reticle"
                        aria-label="Center an object here"
                      >
                        <span></span>
                      </div>{/if}
                  </div>
                </div>
                {#if view === "Today"}<div class="camera-aside">
                    <span class="eyebrow">LOOKING OUT FOR</span
                    >{#if activeWatches.length}<strong
                        ><i class="status-dot green"></i>{activeWatches[0]
                          .instruction}</strong
                      >{:else}<strong>The everyday little things.</strong>{/if}
                    <p>
                      Visual notes become memories. Watches become timely texts.
                    </p>
                    <div class="divider"></div>
                    <span class="eyebrow">LAST NOTICED</span>
                    <p class="last-noticed">
                      {data?.observations[0]?.description ??
                        "Nothing tucked away just yet. Every little memory starts somewhere."}
                    </p>
                  </div>{/if}
              </div>
              <div class="panel-footer">
                <span
                  ><Icon name="lock" size={13} /> Frames analyzed · clips off</span
                ><button
                  class="text-button"
                  onclick={() => {
                    showReticle = true;
                    prompt("What is in the center of your camera frame?");
                  }}>Identify <Icon name="arrow" size={14} /></button
                >
              </div>
            </section>
            {#if view === "Live view"}<div class="camera-tools">
                <button class="button secondary" onclick={toggleCamera}
                  ><Icon
                    name={status?.camera_enabled ? "pause" : "play"}
                    size={16}
                  />{status?.camera_enabled
                    ? "Let Peeki rest"
                    : "Wake Peeki up"}</button
                ><button
                  class="button secondary"
                  onclick={() => (showReticle = !showReticle)}
                  ><Icon name="scan" size={16} />{showReticle
                    ? "Hide reticle"
                    : "Show reticle"}</button
                ><button class="button secondary" onclick={() => feedVersion++}
                  ><Icon name="refresh" size={16} />Reconnect preview</button
                ><span class="subtle"
                  >{status?.resolution ?? "—"} · frame age {status?.frame_age_s ==
                  null
                    ? "—"
                    : status.frame_age_s + "s"} · {status?.frames_received ?? 0} frames
                  received</span
                >
              </div>{/if}
          {/if}
          {#if view !== "Live view"}
            <section
              class="panel chat-panel"
              class:full-chat={view === "Messages"}
            >
              <div class="panel-heading">
                <div>
                  <h2>Text Peeki <span class="small-heart">♡</span></h2>
                  <span class="eyebrow">PORTAL CHAT · SAME LITTLE BRAIN</span>
                </div>
                <span class="connection" class:online={status?.relay_connected}
                  ><i></i>Relay {status?.relay_connected
                    ? "connected"
                    : "offline"}</span
                >
              </div>
              <div class="chat-body" bind:this={chatBody} aria-live="polite">
                {#if !messages.length}<div class="chat-empty">
                    <div class="chat-still"><Companion scene="greeting" /></div>
                    <h3>A penny for your thoughts?</h3>
                    <p>
                      Ask about a moment, teach a new watch,<br />or just say a
                      little hello.
                    </p>
                    <button
                      class="suggestion-pill"
                      onclick={() => (draft = "What have you seen today?")}
                      >What have you seen today? <Icon
                        name="arrow"
                        size={13}
                      /></button
                    >
                  </div>{/if}
                {#each messages as message, i}<div
                    class="message-row"
                    class:from-user={message.role === "user"}
                  >
                    {#if message.role === "assistant"}<img
                        class="message-avatar"
                        src={mascotImage}
                        alt="Peeki"
                      />{/if}
                    <div class="message">
                      <span class="message-byline"
                        >{message.role === "user"
                          ? "YOU"
                          : "PEEKI"}{#if message.created_at}<span
                            >{formatTime(message.created_at)}</span
                          >{/if}</span
                      >
                      <p>
                        {message.content.replace(
                          /\[memory:([a-f0-9-]+)\]/g,
                          "",
                        )}
                      </p>
                      {#if message.role === "assistant"}{#each [...message.content.matchAll(/\[memory:([a-f0-9-]+)\]/g)] as match}<button
                            class="memory-link"
                            onclick={() => openMemory(match[1])}
                            ><Icon name="book" size={12} /> View memories</button
                          >{/each}{/if}
                    </div>
                  </div>{/each}
                {#if busy}<div class="typing-indicator">
                    <img
                      src={companionImage("thinking")}
                      alt="Peeki is thinking"
                    /><span><i></i><i></i><i></i></span><small
                      >Peeki’s having a little think…</small
                    >
                  </div>{/if}
              </div>
              <form class="chat-composer" onsubmit={send}>
                <input
                  bind:this={chatInput}
                  bind:value={draft}
                  aria-label="Message Peeki"
                  placeholder="Text Peeki a question…"
                  maxlength="8000"
                  disabled={busy}
                /><button
                  class="send-button"
                  aria-label="Send message"
                  disabled={busy ||
                    !draft.trim() ||
                    !status?.database_connected}
                  ><Icon name="send" size={19} /></button
                >
              </form>
              {#if view === "Messages"}<div class="chat-footnote">
                  <Icon name="lock" size={12} /> Your messages and Peeki’s visual
                  notes live in your memory database.
                </div>{/if}
            </section>
          {/if}
        </div>
      {/if}

      {#if view === "Today"}
        <section class="moments-section">
          <div class="section-heading">
            <div>
              <h2>Little moments, remembered.</h2>
              <p>A few things worth keeping in mind.</p>
            </div>
            <button class="text-button" onclick={() => changeView("Memories")}
              >View all memories <Icon name="right" size={16} /></button
            >
          </div>
          {#if data?.observations.length}<div class="moment-grid">
              {#each data.observations.slice(0, 3) as memory}<button
                  class="moment-card"
                  onclick={() => (selectedMemory = memory)}
                  ><div class="moment-top">
                    <span class="moment-icon"
                      ><Icon
                        name={memory.kind === "identify" ? "scan" : "eye"}
                        size={20}
                      /></span
                    ><span class="eyebrow"
                      >{formatDate(memory.observed_at)} · {formatTime(
                        memory.observed_at,
                      )}</span
                    ><Icon name="arrow" size={16} />
                  </div>
                  <p>{memory.description}</p>
                  <span class="memory-tag"
                    >{memory.kind === "identify"
                      ? "A closer look"
                      : "A visual memory"}</span
                  ></button
                >{/each}
            </div>{:else}<div class="empty-memories">
              <div class="empty-doodle">
                <Icon name="book" size={34} /><span>✧</span>
              </div>
              <div>
                <h3>A little room for your first memory.</h3>
                <p>
                  Once Peeki’s camera connects, the moments will start
                  collecting here.
                </p>
              </div>
              <span class="handwritten"
                >good things take a little looking ♡</span
              >
            </div>{/if}
        </section>
        <section class="learn-section">
          <div class="section-heading">
            <h2>What should Peeki learn next?</h2>
            <span class="eyebrow">A NEW JOB IS JUST A SENTENCE AWAY</span>
          </div>
          <div class="learn-grid">
            {#each [{ icon: "eye", text: "Tell me when someone appears in frame." }, { icon: "book", text: "What happened while I was away?" }, { icon: "cpu", text: "What MCU am I pointing you at?" }] as suggestion}<button
                onclick={() => prompt(suggestion.text)}
                ><span class="learn-icon"
                  ><Icon name={suggestion.icon} size={22} /></span
                ><span
                  ><strong>“{suggestion.text}”</strong><small
                    >SAY IT · PEEKI LEARNS</small
                  ></span
                ><Icon name="arrow" size={15} /></button
              >{/each}
          </div>
        </section>
      {/if}

      {#if view === "Monitors"}
        <section class="companion-shelf watch-shelf">
          <div class="shelf-bear">
            <Companion
              scene={status?.camera_enabled ? "watching" : "sleeping"}
            />
          </div>
          <span class="shelf-detail" aria-hidden="true">✧</span>
        </section>
        <div class="section-heading">
          <span class="subtle"
            >{activeWatches.length} active · semantic matches, not exact keywords</span
          ><button class="button primary" onclick={() => (watchDialog = true)}
            ><Icon name="plus" size={17} /> Teach a new watch</button
          >
        </div>
        {#if !data?.watches.length}<div class="large-empty">
            <span class="empty-lookout" aria-hidden="true">✧</span>
            <h2>What should I keep an eye on?</h2>
            <p>
              People at the door. A pet on the couch. Your printer finishing.<br
              />A new little job is just a sentence away.
            </p>
            <button class="button primary" onclick={() => (watchDialog = true)}
              >Create your first watch <Icon name="plus" size={16} /></button
            >
          </div>{/if}
        <div class="watch-grid">
          {#each data?.watches ?? [] as watch}<article class="watch-card">
              <div class="watch-top">
                <span class="cap-icon"><Icon name="eye" /></span><button
                  class="toggle"
                  class:on={watch.enabled}
                  role="switch"
                  aria-checked={watch.enabled}
                  aria-label={(watch.enabled ? "Pause " : "Enable ") +
                    watch.instruction}
                  onclick={() => toggleWatch(watch)}><span></span></button
                >
              </div>
              <h3>{watch.instruction}</h3>
              <p>
                {watch.enabled
                  ? watch.call_me
                    ? "Peeki will text and call you when this happens."
                    : "Peeki will text you when this happens."
                  : "Resting for now. Your memories stay."}
              </p>
              <div class="watch-bottom">
                <span class="pill" class:live={watch.enabled}
                  >{watch.enabled ? "WATCHING" : "PAUSED"}</span
                ><span class="subtle small watch-extras"
                  >{#if watch.call_me}<span
                      ><Icon name="phone" size={13} /> Calls you</span
                    >{/if}{#if watch.flash_light}<span
                      ><Icon name="sparkles" size={13} /> Flashes</span
                    >{/if}<span><Icon name="bell" size={13} /> Relay card</span
                  ></span
                >
              </div>
            </article>{/each}
        </div>
        {#if data?.notifications.length}<section
            class="panel notification-panel"
          >
            <div class="panel-heading">
              <h2>Little nudges, sent your way.</h2>
              <Icon name="bell" size={18} />
            </div>
            {#each data.notifications as notice}<div class="notification-row">
                <span class="status-dot" class:green={notice.status === "done"}
                ></span>
                <p>
                  {notice.payload.description ?? "Notification content cleared"}
                </p>
                <span class="pill"
                  >{notice.status === "done"
                    ? "SENT"
                    : notice.status.toUpperCase()}</span
                ><time>{formatTime(notice.created_at)}</time>
              </div>{/each}
          </section>{/if}
      {/if}

      {#if view === "Memories"}
        <section class="companion-shelf memory-shelf">
          <div class="shelf-bear"><Companion scene="remembering" /></div>
          <div class="little-books" aria-hidden="true">
            <i></i><i></i><i></i>
          </div>
        </section>
        <form
          class="memory-search"
          onsubmit={(e) => {
            e.preventDefault();
            searchMemories();
          }}
        >
          <div class="search-input">
            <Icon name="search" size={18} /><input
              bind:value={query}
              aria-label="Search memory descriptions"
              placeholder="A person, a package, a little moment…"
            />
          </div>
          <label
            >From <input type="datetime-local" bind:value={startDate} /></label
          ><label
            >Until <input type="datetime-local" bind:value={endDate} /></label
          ><button class="button primary" disabled={searching}
            >Find memories</button
          >
        </form>
        <div class="section-heading">
          <span class="subtle"
            >{searching
              ? "Looking through the little moments…"
              : `${memories.length} memories · newest first`}</span
          ><button
            class="text-button"
            onclick={() => prompt("Summarize what happened today, with times.")}
            ><Icon name="sparkles" size={16} /> Ask for the short version</button
          >
        </div>
        {#if !memories.length}<div class="large-empty">
            <div class="empty-doodle">
              <Icon name="book" size={44} /><span>✧</span>
            </div>
            <h2>No little moments here yet.</h2>
            <p>
              {query || startDate || endDate
                ? "Try different words or a wider time range."
                : "Peeki’s visual notes will appear here as the camera observes your world."}
            </p>
            <span class="subtle small"
              >No log means no recorded observation, not proof that nothing
              happened.</span
            >
          </div>{:else}<div class="memory-timeline">
            {#each memories as memory}<article class="timeline-row">
                <div class="timeline-time">
                  <strong>{formatTime(memory.observed_at)}</strong><small
                    >{formatDate(memory.observed_at)}</small
                  >
                </div>
                <span class="timeline-dot"></span>
                <div class="timeline-card">
                  <div class="moment-top">
                    <span class="memory-tag"
                      >{memory.kind === "identify"
                        ? "A closer look"
                        : "Visual log"}</span
                    >{#if memory.metadata.elapsed_seconds}<span
                        class="subtle small"
                        >{Math.round(memory.metadata.elapsed_seconds)}s since
                        previous frame</span
                      >{/if}<button
                      class="icon-button"
                      aria-label={memory.saved ? "Memory saved" : "Save memory"}
                      onclick={() => saveMemory(memory)}
                      ><Icon
                        name={memory.saved ? "check" : "bookmark"}
                        size={17}
                      /></button
                    >
                  </div>
                  {#if memory.has_snapshot}<button
                      class="memory-snapshot"
                      aria-label="Open this memory and its picture"
                      onclick={() => openMemory(memory.id)}
                      ><img
                        src={snapshotImage(memory.id)}
                        alt=""
                        loading="lazy"
                      /></button
                    >{/if}
                  <p>{memory.description}</p>
                  {#if memory.change_description}<div class="change-note">
                      <Icon
                        name="sparkles"
                        size={14}
                      />{memory.change_description}
                    </div>{/if}
                </div>
              </article>{/each}
          </div>{/if}
      {/if}

      <footer class="page-footer">
        <span
          ><img src={mascotImage} alt="" /> Small companion. Thoughtful little memories.</span
        ><span
          >MADE WITH A LITTLE CURIOSITY <span class="little-heart">♡</span><b
            >peeki.tech</b
          ></span
        >
      </footer>
    </main>
  </div>
{/if}

{#if watchDialog}
  <Modal title="watch-title" onClose={() => (watchDialog = false)}>
    <button
      class="icon-button modal-close"
      aria-label="Close"
      onclick={() => (watchDialog = false)}><Icon name="close" /></button
    ><span class="cap-icon"><Icon name="eye" size={25} /></span>
    <h2 id="watch-title">A new little thing to notice.</h2>
    <p>
      Describe an event in your own words. Peeki will match what it sees and
      send you a text.
    </p>
    <form onsubmit={createWatch}>
      <label for="watch">What should Peeki look out for?</label><textarea
        id="watch"
        bind:value={watchDraft}
        required
        maxlength="2000"
        rows="4"
        placeholder="Let me know when someone appears in frame…"
      ></textarea><span class="subtle small"
        ><Icon name="bell" size={13} /> Alerts go to your paired Relay chat.</span
      ><button
        class="button primary"
        disabled={savingWatch ||
          !watchDraft.trim() ||
          !status?.database_connected}
        >{savingWatch ? "Tucking that away…" : "Teach Peeki"}<Icon
          name="sparkles"
          size={17}
        /></button
      >
    </form>
  </Modal>
{/if}
{#if settingsOpen}
  <Modal
    title="settings-title"
    extraClass="settings-modal"
    onClose={() => (settingsOpen = false)}
  >
    <button
      class="icon-button modal-close"
      aria-label="Close settings"
      onclick={() => (settingsOpen = false)}><Icon name="close" /></button
    >
    <h2 id="settings-title">Peeki’s little setup.</h2>
    <p>One camera. One memory. Your own little space.</p>
    <div class="settings-status">
      {#each [{ label: "Neon memory", ok: status?.database_connected, detail: "NEON_DATABASE_URL" }, { label: "Claude vision & conversation", ok: status?.vision_configured, detail: "ANTHROPIC_API_KEY" }, { label: "Relay bot", ok: status?.relay_connected, detail: "uv run agent.py" }, { label: "Wi-Fi camera", ok: status?.connected, detail: "https://peeki.tech/api/device/frames" }, { label: "Sensors", ok: !!(status?.sensors?.rfid || status?.sensors?.sonar), detail: sensorSummary(status) }] as item}<div
        >
          <span class="status-dot" class:green={item.ok}></span><strong
            >{item.label}</strong
          ><span class="pill">{item.ok ? "CONNECTED" : "WAITING"}</span><code
            >{item.detail}</code
          >
        </div>{/each}
    </div>
    <p class="setup-note">
      Settings live in <code>.env.local</code>. The portal and API share
      <strong>peeki.tech</strong> through Cloudflare Tunnel. Camera and agent have
      their own access tokens.
    </p>
    <div class="settings-toggle">
      <div>
        <strong><Icon name="image" size={15} /> Keep little pictures</strong>
        <span class="subtle small"
          >Each new memory keeps a small snapshot for {status?.snapshot_hours ??
            24} hours, shown here and on Relay alerts. Turning this off deletes them
          all.</span
        >
      </div>
      <button
        class="toggle"
        class:on={status?.snapshots_enabled}
        role="switch"
        aria-checked={!!status?.snapshots_enabled}
        aria-label="Keep snapshot pictures"
        disabled={!status?.database_connected}
        onclick={toggleSnapshots}><span></span></button
      >
    </div>
    <div class="settings-actions">
      <button class="button secondary" onclick={toggleCamera}
        ><Icon
          name={status?.camera_enabled ? "pause" : "play"}
          size={16}
        />{status?.camera_enabled ? "Pause capture" : "Resume capture"}</button
      ><button
        class="button secondary"
        disabled={!status?.relay_connected}
        onclick={callMe}><Icon name="phone" size={16} /> Call my phone</button
      ><button
        class="text-button"
        onclick={async () => {
          await api("/api/session", { method: "DELETE" });
          authenticated = false;
          settingsOpen = false;
          eventSource?.close();
        }}><Icon name="logout" size={16} /> Lock portal</button
      >
    </div>
    <p class="small subtle">
      Text logs are stored. {status?.snapshots_enabled
        ? "Small pictures expire on their own."
        : "Images are not."} Video clips never are. Ask Peeki to “forget today” to
      remove memories and their pictures.
    </p>
  </Modal>
{/if}
{#if selectedMemory}
  <Modal title="memory-title" onClose={() => (selectedMemory = null)}>
    <button
      class="icon-button modal-close"
      aria-label="Close memory"
      onclick={() => (selectedMemory = null)}><Icon name="close" /></button
    ><span class="cap-icon"><Icon name="book" /></span>
    <h2 id="memory-title">A moment, remembered.</h2>
    <span class="eyebrow"
      >{formatDate(selectedMemory.observed_at)} · {formatTime(
        selectedMemory.observed_at,
      )}</span
    >
    {#if selectedMemory.has_snapshot}<img
        class="memory-picture"
        src={snapshotImage(selectedMemory.id)}
        alt="What Peeki saw at this moment"
      />{/if}
    <p class="memory-detail">{selectedMemory.description}</p>
    {#if selectedMemory.change_description}<p class="change-note">
        {selectedMemory.change_description}
      </p>{/if}<button
      class="button primary"
      onclick={() => selectedMemory && saveMemory(selectedMemory)}
      ><Icon
        name={selectedMemory.saved ? "check" : "bookmark"}
        size={16}
      />{selectedMemory.saved ? "Tucked away" : "Keep this memory"}</button
    >
    <p class="subtle small">
      {selectedMemory.has_snapshot
        ? `A text memory with a small picture that expires within ${status?.snapshot_hours ?? 24} hours.`
        : "A text memory. No image or clip was retained."}
    </p>
  </Modal>
{/if}
{#if toast}<div class="toast" role="status">
    <Icon name="check" size={17} />{toast}
  </div>{/if}
