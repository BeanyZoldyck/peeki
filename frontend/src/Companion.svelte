<script lang="ts">
  import { companionImage } from "./lib";
  let {
    scene = "greeting",
    label,
  }: {
    scene?: "sleeping" | "remembering" | "watching" | "greeting" | "thinking";
    label?: string;
  } = $props();
  const descriptions = {
    sleeping: "Peeki is resting with eyes closed",
    remembering: "Peeki has a little book of memories",
    watching: "Peeki is keeping a little lookout",
    greeting: "Peeki is here to greet you",
    thinking: "Peeki is having a little think",
  };
  const source = $derived(companionImage(scene));
</script>

<div
  class="page-companion"
  class:sleeping={scene === "sleeping"}
  role="img"
  aria-label={label ?? descriptions[scene]}
  data-scene={scene}
>
  <img src={source} alt="" aria-hidden="true" />
</div>

<style>
  .page-companion {
    position: relative;
    width: 100%;
    aspect-ratio: 1;
    pointer-events: none;
  }
  img {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
</style>
