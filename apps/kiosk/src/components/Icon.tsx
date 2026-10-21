// Icons come from the local Material Symbols sprite built by ui/scripts/build.mjs (no icon font,
// no CDN). Decorative by default: the text next to an icon carries the meaning.
import sprite from "../../../../ui/src/icons.svg?url";

interface IconProps {
  name: string;
  className?: string;
  /** Mirrors in right-to-left (arrows). */
  directional?: boolean;
}

export function Icon({ name, className = "", directional = false }: IconProps) {
  const classes = ["icon", directional ? "icon-directional" : "", className].filter(Boolean);
  return (
    <svg className={classes.join(" ")} aria-hidden="true" focusable="false">
      <use href={`${sprite}#${name}`} />
    </svg>
  );
}
