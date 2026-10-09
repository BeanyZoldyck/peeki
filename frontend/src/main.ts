import { mount } from "svelte";
import "@fontsource/dm-sans/latin-400.css";
import "@fontsource/dm-sans/latin-500.css";
import "@fontsource/dm-sans/latin-600.css";
import "@fontsource/nunito/latin-600.css";
import "@fontsource/nunito/latin-700.css";
import "@fontsource/nunito/latin-800.css";
import "./style.css";
import App from "./App.svelte";
import Landing from "./Landing.svelte";

if (location.hostname === "peeki.tech" && location.protocol === "http:") {
  location.replace(
    `https://peeki.tech${location.pathname}${location.search}${location.hash}`,
  );
} else {
  const page = /^\/peeki\/?$/.test(location.pathname) ? App : Landing;
  mount(page, { target: document.getElementById("app")! });
}
