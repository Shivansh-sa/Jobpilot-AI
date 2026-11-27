/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        ink: '#080d12',
        panel: '#101820',
        acid: '#c4f06b',
      },
    },
  },
  plugins: [],
}
