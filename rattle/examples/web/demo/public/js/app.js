const list = document.getElementById("notes");

async function show() {
  const notes = await (await fetch("/api/notes")).json();
  list.replaceChildren(...notes.map((note) => {
    const item = document.createElement("li");
    item.textContent = note.text;
    const remove = document.createElement("button");
    remove.textContent = "Remove";
    remove.onclick = async () => { await fetch(`/api/notes/${note.id}`, { method: "DELETE" }); show(); };
    item.append(remove);
    return item;
  }));
}

document.getElementById("add").onsubmit = async (event) => {
  event.preventDefault();
  const text = document.getElementById("text");
  await fetch("/api/notes", { method: "POST", body: text.value });
  text.value = "";
  show();
};

show();
