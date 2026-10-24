import { imageUrl } from "../api/client";

export function QuestionImage({ sha256, alt }: { sha256: string; alt: string }) {
  return (
    <img
      src={imageUrl(sha256)}
      alt={alt}
      className="max-h-80 w-auto max-w-full rounded-md border border-border bg-surface-lowest object-contain"
      decoding="async"
    />
  );
}
