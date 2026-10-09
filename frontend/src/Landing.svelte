<script lang="ts">
  import { onMount } from "svelte";
  import Icon from "./Icon.svelte";
  import Companion from "./Companion.svelte";

  let email = $state("");
  let consent = $state(false);
  let website = $state("");
  let submitting = $state(false);
  let joined = $state(false);
  let error = $state("");
  let animated = $state(false);
  let activeStep = $state(0);
  let root: HTMLElement;
  const scenes = ["watching", "remembering", "thinking"] as const;
  const steps = [
    { label: "A little lookout", title: "First, Peeki notices.", text: "A Wi-Fi camera gives Peeki a view of your space. When something changes, it turns what it sees into a short description.", prompt: "What's on the desk?", reply: "A notebook, a coffee mug, and a small plant.", icon: "scan" },
    { label: "A memory in words", title: "Then, it remembers.", text: "Those descriptions become a searchable memory. Ask in your own words, and Peeki looks through its observations to help piece things together.", prompt: "What happened while I was away?", reply: "Someone stopped by the desk, then left a package.", icon: "book" },
    { label: "One less thing to check", title: "And keeps you in the loop.", text: "Tell Peeki what matters. Its monitors interpret the scene and send you a message in Relay when your condition is met.", prompt: "Tell me when a package arrives.", reply: "I'll keep a little eye out for a package.", icon: "bell" },
  ];

  onMount(() => {
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    const reveal = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          reveal.unobserve(entry.target);
        }
      }
    }, { threshold: 0.08 });
    root.querySelectorAll("[data-reveal]").forEach((element) => reveal.observe(element));
    animated = !motion.matches;
    const updateMotion = () => { animated = !motion.matches; };
    motion.addEventListener("change", updateMotion);
    const story = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) activeStep = Number((entry.target as HTMLElement).dataset.step);
      }
    }, { rootMargin: "-15% 0px -40% 0px", threshold: 0.1 });
    root.querySelectorAll("[data-step]").forEach((element) => story.observe(element));
    return () => {
      reveal.disconnect();
      story.disconnect();
      motion.removeEventListener("change", updateMotion);
    };
  });

  async function signup(event: SubmitEvent) {
    event.preventDefault();
    if (submitting) return;
    submitting = true;
    error = "";
    try {
      const response = await fetch("/api/waitlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: email.trim(), consent, website }),
      });
      if (!response.ok) {
        if (response.status === 429) throw new Error("A few too many requests. Please try again in a minute.");
        if (response.status === 422) throw new Error("Please check your email and agree to early-access updates.");
        throw new Error("Signups are temporarily unavailable. Please try again soon.");
      }
      joined = true;
      email = "";
    } catch (e) {
      error = e instanceof TypeError ? "Couldn't connect. Check your connection and try again." : (e as Error).message;
    } finally {
      submitting = false;
    }
  }
</script>

<svelte:head>
  <title>Peeki — a little eye on things</title>
  <meta name="description" content="Meet Peeki, a Wi-Fi camera companion with a memory you can ask. Identify what's in view, recall your day, and get thoughtful alerts. Join early access." />
</svelte:head>

{#snippet signupForm(id: string)}
  {#if joined}
    <div class="signup-success" role="status"><span><Icon name="check" /></span><div><strong>You're on the list. ♡</strong><p>We'll email you when there's early-access news.</p></div></div>
  {:else}
    <form class="signup-form" onsubmit={signup} aria-label="Join Peeki early access">
      <label class="sr-only" for={`${id}-email`}>Email address</label>
      <div class="email-row">
        <input id={`${id}-email`} name="email" type="email" autocomplete="email" placeholder="Your email address" maxlength="254" required bind:value={email} aria-describedby={`${id}-note ${id}-error`} />
        <button class="cta" type="submit" disabled={submitting}>{submitting ? "Joining…" : "Join early access"}<Icon name="right" size={17} /></button>
      </div>
      <div class="honeypot" aria-hidden="true"><label for={`${id}-website`}>Leave this empty</label><input id={`${id}-website`} name="website" tabindex="-1" autocomplete="off" bind:value={website} /></div>
      <label class="consent" id={`${id}-note`}><input type="checkbox" required bind:checked={consent} /><span>Email me about Peeki early access. See <a href="#privacy">how we use your email</a>.</span></label>
      <p class="form-error" id={`${id}-error`} role="alert">{error}</p>
    </form>
  {/if}
{/snippet}

<div class="landing" class:motion-enabled={animated} bind:this={root}>
  <a class="skip-link" href="#main">Skip to content</a>
  <header class="landing-header">
    <a class="landing-brand" href="/" aria-label="Peeki home">peeki<span>♡</span></a>
    <nav aria-label="Main navigation"><a href="#features">Little superpowers</a><a href="#how-it-works">How it works</a></nav>
    <a class="portal-link" href="/peeki">Open your Peeki <Icon name="arrow" size={16} /></a>
  </header>

  <main id="main">
    <section class="landing-hero">
      <div class="landing-hero-copy">
        <div class="intro-badge"><span></span> A little companion. A different kind of camera.</div>
        <h1>A little eye<br />on things.<br /><em>A memory<br />you can ask.</em></h1>
        <p class="hero-description">Meet Peeki. It notices what's happening, remembers in words, and helps you find the little things you might have missed.</p>
        {@render signupForm("hero")}
        <p class="early-note">Something small is on its way. Be one of the first to meet it.</p>
      </div>
      <div class="hero-art" aria-label="Illustration of Peeki with example questions and observations">
        <div class="art-ring ring-one"></div><div class="art-ring ring-two"></div>
        <div class="art-spark spark-one">✦</div><div class="art-spark spark-two">✧</div>
        <div class="hero-bear"><Companion scene="greeting" /></div>
        <div class="floating-card question-card"><span class="mini-icon"><Icon name="chat" size={18} /></span><div><small>JUST ASK PEEKI</small><p>“What did I miss?”</p></div></div>
        <div class="floating-card memory-card"><span class="mini-icon sage"><Icon name="book" size={18} /></span><div><small>A LITTLE MEMORY</small><p>A package arrived at the desk.</p><span class="example-time">Illustrative example · 2:14 pm</span></div></div>
        <div class="bear-caption"><span></span> a little eye on things ♡</div>
      </div>
    </section>

    <div class="promise-strip" aria-label="Peeki at a glance"><span><Icon name="scan" size={17} /> Sees the scene</span><i>✦</i><span><Icon name="book" size={17} /> Remembers in words</span><i>✦</i><span><Icon name="chat" size={17} /> Talks it through</span></div>

    <section class="features section-wrap" id="features">
      <div class="landing-section-heading" data-reveal><span class="kicker">SMALL BEAR. LITTLE SUPERPOWERS.</span><h2>More than a view.<br /><em>A little understanding.</em></h2><p>Less scrolling through footage. More asking what matters.</p></div>
      <div class="feature-grid">
        <article class="feature-card identify-card" data-reveal>
          <span class="feature-icon"><Icon name="scan" size={23} /></span><h3>Curiosity, meet Identify.</h3><p>Ask about an object or the scene in front of Peeki. It takes a fresh look to help you understand what's there.</p>
          <div class="identify-demo" aria-label="Illustrative identification example"><div class="scan-corner top-left"></div><div class="scan-corner bottom-right"></div><span class="plant">🪴</span><span class="identify-tag"><Icon name="sparkles" size={14} /> A small potted plant</span></div>
          <span class="card-footnote">A fresh look, not a guess from an old memory.</span>
        </article>
        <article class="feature-card recall-card" data-reveal>
          <span class="feature-icon"><Icon name="search" size={23} /></span><h3>Your words are the query.</h3><p>“Did anyone stop by?” “What changed this morning?” Ask naturally. Peeki searches its written observations and talks you through what it found.</p>
          <div class="sample-chat"><span>What happened while I was away?</span><div><Icon name="book" size={17} /><p>Someone left a package on the desk.<small>Example answer from a recorded observation</small></p></div></div>
        </article>
        <article class="feature-card monitor-card" data-reveal>
          <span class="feature-icon"><Icon name="bell" size={23} /></span><h3>“Let me know when…”</h3><p>Set a monitor in plain language. Semantic scene matching helps Peeki recognize what you mean and notify you in Relay.</p>
          <div class="monitor-example"><span class="monitor-dot"></span><span>Tell me when a package arrives.</span><Icon name="check" size={17} /></div>
        </article>
        <article class="feature-card voice-card" data-reveal>
          <div><span class="feature-icon"><Icon name="chat" size={23} /></span><h3>A conversation, not a control panel.</h3><p>Text or call Peeki in Relay. Ask about a memory, check the current view, or set a monitor without leaving the conversation.</p><span class="text-pill">Text & voice in Relay <Icon name="heart" size={14} /></span></div>
          <div class="voice-companion"><Companion scene="thinking" /></div>
        </article>
      </div>
    </section>

    <section class="story-section section-wrap" id="how-it-works">
      <div class="landing-section-heading" data-reveal><span class="kicker">A DAY WITH PEEKI</span><h2>It starts with a look.<br /><em>It becomes a little memory.</em></h2></div>
      <div class="story-layout">
        <div class="story-stage">
          <span class="stage-label">SEE → REMEMBER → KEEP IN TOUCH</span>
          <div class="story-bear">{#each scenes as scene, index}<div class:active={activeStep === index} class="story-pose" aria-hidden={activeStep !== index}><Companion {scene} /></div>{/each}</div>
          <div class="stage-dots" aria-hidden="true">{#each scenes as _, index}<span class:active={activeStep === index}></span>{/each}</div>
          <p>One small companion.<br />A little less wondering.</p>
        </div>
        <div class="story-steps">{#each steps as step, index}
          <article class="story-step" data-step={index} data-reveal><span class="step-number">0{index + 1} / {step.label}</span><h3>{step.title}</h3><p>{step.text}</p><div class="story-conversation"><span>“{step.prompt}”</span><div><Icon name={step.icon} size={18} /><p>{step.reply}</p></div><small>Illustrative conversation</small></div></article>
        {/each}</div>
      </div>
    </section>

    <section class="privacy-section section-wrap" id="privacy" data-reveal>
      <div class="privacy-illustration"><Companion scene="sleeping" /></div>
      <div><span class="kicker">A LITTLE CARE GOES A LONG WAY</span><h2>Memories in words.<br /><em>Controls in your hands.</em></h2><p>Peeki keeps descriptive text, not a permanent library of photos or video clips. Pause the camera, save a useful memory, or forget a time range from your portal.</p><p class="privacy-detail">Camera frames are processed by AI providers to describe the scene. Peeki can miss details or get things wrong; it's a companion, not a safety system.</p><details><summary>What happens to my signup email?</summary><p>We store your email address and signup time in our Neon database to send Peeki early-access updates. Signing up doesn't create an account or give access to the private portal. To request removal, reply to an early-access email. We won't display your email publicly.</p></details></div>
    </section>

    <section class="closing section-wrap" id="early-access" data-reveal><span class="kicker">LET'S KEEP A LITTLE EYE ON THINGS</span><h2>A little more in the loop.<br /><em>A little less on your mind.</em></h2><p>Leave your email. We'll let you know when Peeki is ready to meet you.</p><div class="closing-form">{@render signupForm("closing")}</div><span class="closing-heart">♡</span></section>
  </main>
  <footer class="landing-footer"><a class="landing-brand" href="/">peeki<span>♡</span></a><p>A little eye on things.</p><a href="/peeki">Owner portal <Icon name="arrow" size={14} /></a></footer>
</div>

<style>
  .landing { overflow: clip; background: #faf8f5; color: var(--ink); }
  .landing-header, .landing-footer { max-width: 1240px; margin: auto; padding: 25px 48px; display: flex; align-items: center; justify-content: space-between; gap: 24px; }
  .landing-header { border-bottom: 1px solid var(--line); }
  .landing-brand { font: 800 37px/1 "Nunito", sans-serif; letter-spacing: -2px; display: inline-flex; align-items: start; gap: 5px; }
  .landing-brand span { font-size: 20px; color: var(--rose); letter-spacing: 0; }
  nav { flex-direction: row; gap: 28px; font-size: 12px; color: #82736a; }
  nav a:hover, .portal-link:hover { color: var(--rose-dark); }
  .portal-link { display: inline-flex; gap: 7px; align-items: center; font-size: 12px; border: 1px solid #e3d8ce; padding: 11px 16px; border-radius: 999px; background: #fffdf9; }
  .landing-hero { max-width: 1240px; padding: 78px 48px 72px; margin: auto; display: grid; grid-template-columns: 1.05fr 1fr; align-items: center; gap: 34px; }
  .intro-badge { display: flex; align-items: center; gap: 9px; font-size: 10px; color: #8f786b; margin-bottom: 28px; }
  .intro-badge > span, .bear-caption > span { width: 6px; height: 6px; background: #829c7b; border-radius: 50%; box-shadow: 0 0 0 4px #829c7b15; }
  h1 { font-size: clamp(54px, 5.7vw, 78px); font-weight: 800; line-height: 1.04; letter-spacing: -3.8px; }
  em { font-style: normal; color: var(--rose); }
  .hero-description { max-width: 405px; font-size: 15px; color: #88796f; margin: 25px 0 27px; line-height: 1.8; }
  .signup-form { max-width: 490px; position: relative; }
  .email-row { display: flex; gap: 7px; background: #fffdf9; border: 1px solid #e7dcd2; border-radius: 13px; padding: 6px; box-shadow: 0 5px 18px #51433e04; }
  .email-row input { flex: 1; width: 0; background: transparent; border: 0; padding: 10px 12px; border-radius: 7px; font-size: 12px; }
  .cta { display: inline-flex; justify-content: center; align-items: center; gap: 10px; background: var(--rose); color: white; padding: 14px 18px; border-radius: 9px; font-size: 12px; font-weight: 600; transition: background .2s, transform .2s; white-space: nowrap; }
  .cta:hover { background: var(--rose-dark); transform: translateY(-1px); }
  .consent { display: flex; align-items: start; gap: 7px; font-size: 10px; color: #8d7b70; margin-top: 12px; line-height: 1.7; text-align: left; }
  .consent input { accent-color: var(--rose); margin: 2px 0 0; flex-shrink: 0; width: 13px; height: 13px; }
  .consent a { text-decoration: underline; text-underline-offset: 2px; }
  .form-error { color: #a43f4e; font-size: 11px; margin-top: 6px; }
  .form-error:empty { display: none; }
  .early-note { margin-top: 14px; font-size: 10px; color: #9c8b7e; }
  .sr-only, .honeypot { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
  .signup-success { display: flex; align-items: center; gap: 13px; border: 1px solid #d5e1d1; border-radius: 14px; background: #f0f5ed; padding: 20px; text-align: left; }
  .signup-success > span { color: var(--green); }
  .signup-success strong { font-size: 15px; }
  .signup-success p { font-size: 12px; color: #718069; }
  .hero-art { position: relative; min-width: 0; height: 560px; display: grid; place-items: center; }
  .art-ring { position: absolute; border: 1px solid #e9ded0; border-radius: 50%; background: #f4ecdf60; }
  .ring-one { width: 410px; height: 410px; }
  .ring-two { width: 510px; height: 510px; background: transparent; border-style: dashed; opacity: .5; }
  .hero-bear { width: 370px; z-index: 1; filter: drop-shadow(0 18px 17px #8f6e4420); }
  .motion-enabled .hero-bear { animation: bear-float 6s ease-in-out infinite; }
  .art-spark { position: absolute; color: #bd9c70; font-size: 32px; }
  .spark-one { top: 63px; right: 65px; }
  .spark-two { bottom: 115px; left: 22px; font-size: 23px; }
  .floating-card { position: absolute; z-index: 2; display: flex; gap: 12px; align-items: center; background: #fffdf9f5; border: 1px solid #e9e0d5; padding: 17px 19px; border-radius: 14px; box-shadow: 0 12px 30px #7660450a; }
  .question-card { top: 65px; left: 0; transform: rotate(-5deg); }
  .memory-card { right: -12px; bottom: 72px; transform: rotate(3deg); }
  .floating-card small { font-size: 7px; letter-spacing: 1.5px; color: #a49587; }
  .floating-card p { font-size: 12px; font-weight: 500; margin-top: 3px; }
  .mini-icon { display: grid; place-items: center; width: 35px; height: 35px; border-radius: 11px; background: #f5e7e5; color: var(--rose); }
  .mini-icon.sage { background: #edf1e7; color: var(--green); }
  .example-time { font-size: 8px; color: #a19387; }
  .bear-caption { position: absolute; bottom: 14px; display: flex; align-items: center; gap: 9px; font-size: 10px; color: #9d8876; letter-spacing: .5px; }
  .promise-strip { display: flex; justify-content: center; align-items: center; gap: 65px; padding: 26px 30px; border-block: 1px solid var(--line); background: #f5f0e9; }
  .promise-strip > span { display: flex; align-items: center; gap: 10px; font-size: 11px; color: #8d7868; }
  .promise-strip i { font-size: 9px; font-style: normal; color: #baa793; }
  .section-wrap { max-width: 1180px; margin: auto; padding: 100px 48px; scroll-margin-top: 24px; }
  .landing-section-heading { margin-bottom: 42px; }
  .kicker { display: block; font-size: 8px; letter-spacing: 2px; font-weight: 600; color: #a38978; margin-bottom: 18px; }
  h2 { font-size: clamp(32px, 3.5vw, 45px); line-height: 1.15; letter-spacing: -1.8px; }
  .landing-section-heading > p { font-size: 13px; color: #928072; margin-top: 16px; }
  .feature-grid { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 18px; }
  .feature-card { border: 1px solid #e9dfd3; border-radius: 20px; padding: 28px; background: #fffdf9; overflow: hidden; }
  .feature-icon { display: flex; color: var(--rose); margin-bottom: 24px; }
  .feature-card h3 { font-size: 21px; line-height: 1.25; letter-spacing: -.6px; }
  .feature-card > p, .voice-card p { font-size: 12px; line-height: 1.85; color: #8e7c6f; margin-top: 12px; }
  .identify-card { grid-row: span 2; background: #f3eee4; }
  .identify-demo { position: relative; height: 214px; margin: 30px 0 22px; display: grid; place-items: center; border: 1px solid #e5d8c6; background: #f8f4ec; border-radius: 16px; }
  .plant { font-size: 87px; line-height: 1; filter: saturate(.6); }
  .identify-tag { position: absolute; bottom: 17px; display: flex; align-items: center; gap: 6px; font-size: 10px; color: #7d846d; border-radius: 6px; padding: 6px 10px; background: #fffdf9; border: 1px solid #e4e6d5; }
  .scan-corner { position: absolute; width: 25px; height: 25px; border-color: #a89777; border-style: solid; }
  .top-left { top: 18px; left: 18px; border-width: 1px 0 0 1px; }
  .bottom-right { bottom: 18px; right: 18px; border-width: 0 1px 1px 0; }
  .card-footnote { display: block; font-size: 10px; line-height: 1.7; color: #a18b75; }
  .recall-card { grid-column: span 2; }
  .sample-chat { margin-top: 24px; font-size: 11px; }
  .sample-chat > span { display: block; margin-left: 70px; padding: 12px 15px; background: #f6ebe8; color: #a46a6a; border-radius: 12px 12px 3px 12px; }
  .sample-chat > div { margin: 12px 30px 0 0; display: flex; gap: 10px; align-items: start; padding: 14px; background: #f7f5ef; border-radius: 12px 12px 12px 3px; color: #8b7c68; }
  .sample-chat small { display: block; font-size: 8px; color: #a89887; margin-top: 4px; }
  .monitor-card { background: #eff2e9; }
  .monitor-card .feature-icon { color: #7d926d; }
  .monitor-example { display: flex; align-items: center; gap: 8px; margin-top: 23px; background: #fffdf9a6; padding: 12px; border-radius: 10px; font-size: 9px; color: #7c886c; }
  .monitor-example > :global(svg) { margin-left: auto; }
  .monitor-dot { width: 5px; height: 5px; background: #8ca07c; border-radius: 50%; flex-shrink: 0; }
  .voice-card { background: #f6eae7; position: relative; }
  .voice-card h3 { max-width: 230px; }
  .voice-card p { padding-bottom: 70px; }
  .text-pill { display: inline-flex; align-items: center; gap: 8px; font-size: 9px; color: #a16a72; }
  .voice-companion { width: 115px; position: absolute; bottom: -5px; right: -8px; transform: rotate(-8deg); }
  .story-section { border-top: 1px solid var(--line); }
  .story-layout { display: grid; grid-template-columns: 1fr 1fr; gap: 90px; align-items: start; }
  .story-stage { position: sticky; top: 50px; border-radius: 24px; background: #f1ebe1; border: 1px solid #e9dfd1; padding: 35px 22px; text-align: center; }
  .stage-label { font-size: 7px; letter-spacing: 1.7px; color: #a38e78; }
  .story-bear { position: relative; height: 280px; margin-top: 18px; }
  .story-pose { position: absolute; inset: 0; width: 280px; max-width: 100%; margin: auto; opacity: 0; transform: translateY(10px); transition: opacity .5s, transform .5s; }
  .story-pose.active { opacity: 1; transform: translateY(0); }
  .stage-dots { display: flex; justify-content: center; gap: 7px; margin: 14px 0 20px; }
  .stage-dots span { width: 5px; height: 5px; border-radius: 50%; background: #d7cbbb; transition: background .3s; }
  .stage-dots span.active { background: var(--rose); }
  .story-stage > p { font: 700 18px/1.5 "Nunito", sans-serif; color: #9b8270; }
  .story-step { min-height: 430px; padding: 46px 0 70px; border-bottom: 1px solid var(--line); }
  .story-step:last-child { border: 0; }
  .step-number { display: block; color: #b28a7b; font-size: 10px; margin-bottom: 21px; }
  .story-step h3 { font-size: 29px; letter-spacing: -1px; }
  .story-step > p { font-size: 13px; color: #918072; margin-top: 18px; line-height: 1.9; }
  .story-conversation { margin-top: 24px; font-size: 11px; }
  .story-conversation > span { display: block; color: #ac7780; margin-bottom: 11px; }
  .story-conversation > div { display: flex; gap: 10px; align-items: start; border: 1px solid #e8dfd2; background: #fffdf9; border-radius: 12px; padding: 15px; color: #8d7d68; }
  .story-conversation > small { display: block; font-size: 8px; color: #aa998a; margin-top: 8px; }
  .privacy-section { display: grid; grid-template-columns: .7fr 1fr; gap: 65px; align-items: center; border-block: 1px solid var(--line); }
  .privacy-illustration { width: 280px; max-width: 100%; justify-self: center; }
  .privacy-section p { font-size: 13px; color: #8f7e70; margin-top: 20px; max-width: 470px; }
  .privacy-section .privacy-detail { font-size: 11px; color: #a08c7a; }
  details { margin-top: 22px; border-top: 1px solid var(--line); padding-top: 17px; }
  summary { cursor: pointer; font-size: 11px; color: #977967; }
  details p { font-size: 11px !important; }
  .closing { text-align: center; position: relative; padding-block: 108px; }
  .closing > p { margin-top: 23px; font-size: 13px; color: #927e6e; }
  .closing-form { max-width: 480px; margin: 28px auto 0; }
  .closing-heart { display: block; margin-top: 32px; color: #c28b94; font-size: 32px; }
  .landing-footer { border-top: 1px solid var(--line); padding-block: 28px; }
  .landing-footer .landing-brand { font-size: 28px; }
  .landing-footer p { font-size: 10px; color: #a08b78; }
  .landing-footer > a:last-child { display: flex; align-items: center; gap: 6px; font-size: 10px; color: #94796a; }
  .skip-link { position: absolute; top: -100px; left: 15px; z-index: 100; padding: 12px; background: white; }
  .skip-link:focus { top: 12px; }
  .motion-enabled [data-reveal] { transition: opacity .7s ease, transform .7s ease; }
  .motion-enabled [data-reveal]:not(.is-visible) { opacity: 0; transform: translateY(24px); }
  @keyframes bear-float { 0%, 100% { transform: translateY(0) rotate(-1deg); } 50% { transform: translateY(-12px) rotate(1deg); } }
  @media (max-width: 1000px) {
    .landing-hero { padding-inline: 32px; gap: 15px; }
    h1 { font-size: 62px; }
    .hero-art { height: 480px; }
    .hero-bear { width: 300px; }
    .ring-one { width: 310px; height: 310px; }
    .ring-two { width: 390px; height: 390px; }
    .floating-card { padding: 13px; }
    .memory-card { right: -5px; bottom: 55px; }
    .promise-strip { gap: 30px; }
    .feature-grid { grid-template-columns: 1fr 1fr; }
    .recall-card { grid-column: auto; }
    .identify-card { grid-row: auto; }
    .story-layout { gap: 45px; }
    .email-row { flex-wrap: wrap; }
    .email-row input { width: 100%; flex-basis: 100%; }
    .cta { width: 100%; }
  }
  @media (max-width: 700px) {
    .landing-header, .landing-footer { padding: 22px 23px; gap: 12px; }
    .landing-brand { font-size: 33px; }
    nav { display: none; }
    .portal-link { font-size: 10px; padding: 10px 13px; }
    .landing-hero { grid-template-columns: 1fr; padding: 48px 25px 30px; gap: 15px; }
    h1 { font-size: clamp(52px, 12vw, 74px); letter-spacing: -2.8px; }
    .hero-description { font-size: 14px; max-width: 440px; }
    .intro-badge { font-size: 8px; margin-bottom: 24px; }
    .email-row { flex-wrap: nowrap; }
    .email-row input { width: 0; flex-basis: auto; padding-inline: 8px; font-size: 11px; }
    .cta { width: auto; font-size: 10px; padding: 14px 12px; gap: 6px; }
    .hero-art { height: 415px; margin-top: 15px; }
    .hero-bear { width: 290px; }
    .question-card { top: 27px; left: 0; }
    .memory-card { bottom: 47px; right: 0; }
    .ring-two { width: 360px; height: 360px; }
    .spark-one { right: 22px; top: 55px; }
    .floating-card p { font-size: 10px; }
    .floating-card small { font-size: 6px; }
    .promise-strip { padding: 22px 20px; gap: 20px; flex-wrap: wrap; }
    .promise-strip > span { font-size: 9px; gap: 6px; }
    .promise-strip i { display: none; }
    .section-wrap { padding: 64px 25px; }
    h2 { font-size: 34px; letter-spacing: -1.4px; }
    .feature-grid { grid-template-columns: 1fr; gap: 15px; }
    .feature-card { padding: 25px; }
    .identify-demo { height: 190px; }
    .voice-card p { padding-bottom: 50px; max-width: 350px; }
    .story-layout { grid-template-columns: 1fr; gap: 0; }
    .story-stage { position: relative; top: auto; padding: 24px 20px; }
    .story-bear { height: 210px; }
    .story-pose { width: 210px; }
    .story-step { min-height: 0; padding: 38px 0; }
    .story-step h3 { font-size: 27px; }
    .privacy-section { grid-template-columns: 1fr; gap: 20px; }
    .privacy-illustration { width: 195px; }
    .closing > p { font-size: 12px; }
    .landing-footer p { display: none; }
  }
  @media (prefers-reduced-motion: reduce) {
    .landing *, .landing *::before, .landing *::after { animation: none !important; transition: none !important; scroll-behavior: auto !important; }
  }
</style>
