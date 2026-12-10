const port = document.getElementById("port") as HTMLInputElement;
const token = document.getElementById("token") as HTMLInputElement;
const statusLine = document.getElementById("status") as HTMLElement;

void chrome.storage.local.get(["port", "token"]).then((saved) => {
  port.value = String(saved.port ?? 8765);
  token.value = String(saved.token ?? "");
});

document.getElementById("save")?.addEventListener("click", async () => {
  await chrome.storage.local.set({ port: Number(port.value) || 8765, token: token.value.trim() });
  const reply = (await chrome.runtime.sendMessage({ type: "health" })) as {
    ok: boolean;
    error?: string;
  };
  statusLine.textContent = reply.ok
    ? "Conectado a argospipe serve."
    : `Sin conexión: ${reply.error}. ¿Corre argospipe serve?`;
});

export {};
