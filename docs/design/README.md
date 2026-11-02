# Design system

The look of every Momtahan screen comes from here; how screens behave is in
[../UX_SPEC.md](../UX_SPEC.md).

- [DESIGN.md](DESIGN.md): the design system (colours, type, spacing, shape, components). Its
  tokens are implemented in `ui/src/theme.css`: change a value there, never in a template.
- [kiosk-mock.png](kiosk-mock.png): the reference screen (the student kiosk during an exam).
- [kiosk-mock.html](kiosk-mock.html): the mock's source, **for reference only**. It loads
  Tailwind and fonts from CDNs, which our apps must never do (the labs are offline and the CSP
  allows only our own files); the real components are in `ui/src/components.css`.
