<script lang="ts">
  import { onMount } from "svelte";
  let {
    state: mood = "idle",
    large = false,
  }: { state?: string; large?: boolean } = $props();
  let reducedMotion = $state(false);
  onMount(() => {
    const media = matchMedia("(prefers-reduced-motion: reduce)");
    reducedMotion = media.matches;
    const change = () => (reducedMotion = media.matches);
    media.addEventListener("change", change);
    return () => media.removeEventListener("change", change);
  });
</script>

<div class:large class="mascot-scene" aria-label={`Peeki is ${mood}`}>
  {#if reducedMotion}
    <img
      class="mascot-video"
      src="/media/poster.png"
      alt="Peeki, your little bear companion"
    />
  {:else}
    <video
      class="mascot-video"
      src={mood === "talking" ? "/media/talking.mp4" : "/media/listening.mp4"}
      poster="/media/poster.png"
      autoplay
      loop
      muted
      playsinline
      aria-hidden="true"
    ></video>
  {/if}
  {#if mood === "thinking" || mood === "recalling"}
    <div class="thought-bubble" aria-hidden="true"><i></i><i></i><i></i></div>
  {/if}
  {#if mood === "watching"}<span class="tiny-sparkle one" aria-hidden="true"
      >✧</span
    >{/if}
</div>
