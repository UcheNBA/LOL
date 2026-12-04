(() => {
    const input = document.querySelector("#profile-avatar-file");
    const preview = document.querySelector("#profile-avatar-preview");
    const fileName = document.querySelector("#profile-photo-name");
    if (!input || !preview || !fileName) return;

    let previewUrl = "";
    input.addEventListener("change", () => {
        const file = input.files?.[0];
        if (!file) return;
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        previewUrl = URL.createObjectURL(file);

        const image = document.createElement("img");
        image.alt = "Selected profile photo preview";
        image.src = previewUrl;
        preview.replaceChildren(image);
        fileName.textContent = file.name;
    });

    window.addEventListener("pagehide", () => {
        if (previewUrl) URL.revokeObjectURL(previewUrl);
    }, { once: true });
})();
