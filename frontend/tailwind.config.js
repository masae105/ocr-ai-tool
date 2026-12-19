/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: [
          "Inter",
          "Noto Sans JP",
          "Yu Gothic UI",
          "Meiryo",
          "sans-serif",
        ],
      },
      boxShadow: {
        panel: "0 2px 12px rgba(27, 44, 38, 0.045)",
      },
    },
  },
  plugins: [],
};
