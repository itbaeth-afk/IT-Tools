/** @type {import('tailwindcss').Config} */
export default {
  content: ['./src/renderer/index.html', './src/renderer/src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Inter"', '"Noto Sans Thai"', 'system-ui', 'sans-serif']
      },
      colors: {
        pastel: {
          yellow: '#FFF3C4',
          pink: '#FADDE1',
          blue: '#C7E7FF',
          mint: '#CFF5E7'
        },
        ink: {
          900: '#1F2430',
          700: '#3A4152',
          500: '#6B7280'
        }
      },
      backgroundImage: {
        'app-gradient':
          'linear-gradient(135deg, #FFF3C4 0%, #FADDE1 35%, #C7E7FF 70%, #CFF5E7 100%)'
      },
      boxShadow: {
        glass: '0 8px 32px 0 rgba(31, 36, 48, 0.12)',
        'glass-inset': 'inset 0 1px 0 0 rgba(255, 255, 255, 0.6)'
      },
      backdropBlur: {
        glass: '20px'
      },
      borderRadius: {
        glass: '20px'
      }
    }
  },
  plugins: []
}
