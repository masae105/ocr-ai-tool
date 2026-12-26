const MAX_IMAGE_SIDE = 1600;
const JPEG_QUALITY = 0.85;

export async function prepareImageForUpload(file: File): Promise<File> {
  if (!file.type.startsWith("image/")) return file;

  try {
    const image = await createImageBitmap(file);
    try {
      const longestSide = Math.max(image.width, image.height);
      if (longestSide <= MAX_IMAGE_SIDE && file.type === "image/jpeg") {
        return file;
      }

      const scale = Math.min(1, MAX_IMAGE_SIDE / longestSide);
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(image.width * scale));
      canvas.height = Math.max(1, Math.round(image.height * scale));
      const context = canvas.getContext("2d");
      if (!context) throw new Error("画像を描画できませんでした。");
      context.fillStyle = "#fff";
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(image, 0, 0, canvas.width, canvas.height);

      const blob = await new Promise<Blob | null>((resolve) => {
        canvas.toBlob(resolve, "image/jpeg", JPEG_QUALITY);
      });
      if (!blob || blob.type !== "image/jpeg") {
        throw new Error("JPEG に変換できませんでした。");
      }
      return new File([blob], `${file.name.replace(/\.[^.]+$/, "")}.jpg`, {
        type: "image/jpeg",
        lastModified: file.lastModified,
      });
    } finally {
      image.close();
    }
  } catch (error) {
    console.warn("画像を変換できなかったため、元のファイルを送信します。", error);
    return file;
  }
}
