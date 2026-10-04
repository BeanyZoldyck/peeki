<script lang="ts">
  import { companionImage } from "./lib";
  let {
    state: mood = "idle",
    large = false,
  }: { state?: string; large?: boolean } = $props();
</script>

<div class:large class="mascot-scene" aria-label={`Peeki is ${mood}`}>
  <img
    class="mascot-video"
    src={companionImage("original")}
    alt="Peeki, your little bear companion"
  />
  {#if mood === "thinking" || mood === "recalling"}
    <div class="thought-bubble" aria-hidden="true"><i></i><i></i><i></i></div>
  {/if}
  {#if mood === "watching"}<span class="tiny-sparkle one" aria-hidden="true"
      >✧</span
    >{/if}
</div>
