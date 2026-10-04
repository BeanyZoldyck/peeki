<script lang="ts">
  import { onMount } from "svelte";
  import type { Snippet } from "svelte";
  let {
    title,
    onClose,
    children,
    extraClass = "",
  }: {
    title: string;
    onClose: () => void;
    children: Snippet;
    extraClass?: string;
  } = $props();
  let dialog = $state<HTMLDialogElement>();
  onMount(() => {
    dialog?.showModal();
  });
</script>

<dialog
  bind:this={dialog}
  class="modal {extraClass}"
  aria-labelledby={title}
  onclose={onClose}
>
  {@render children()}
</dialog>
