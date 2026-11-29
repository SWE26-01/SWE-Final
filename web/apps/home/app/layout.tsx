import type { Metadata } from "next"
import { Geist, Geist_Mono } from "next/font/google"
import { connection } from "next/server"

import { LinksProvider } from "@workspace/core/components/links"
import { appLinks } from "@workspace/core/links"
import "@workspace/ui/globals.css"
import { Toaster } from "@workspace/ui/components/sonner"
import { TooltipProvider } from "@workspace/ui/components/tooltip"
import { cn } from "@workspace/ui/lib/utils"

import { ThemeProvider } from "@/components/theme-provider"

const geist = Geist({ subsets: ["latin"], variable: "--font-sans" })
const fontMono = Geist_Mono({ subsets: ["latin"], variable: "--font-mono" })

export const viewport = { themeColor: "#2f6fe4" }

export const metadata: Metadata = {
  title: "스마트홈",
  description: "Spaces, devices and the agents that run them, live from Agent Cloud.",
}

export default async function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  await connection() // the other apps' addresses (CLOUD_APP_URL ...) are read per request, not baked into the build
  return (
    <html lang="ko" suppressHydrationWarning className={cn("antialiased", fontMono.variable, "font-sans", geist.variable)}>
      <body>
        <ThemeProvider>
          <LinksProvider links={appLinks(process.env)}>
            <TooltipProvider>
              {children}
              <Toaster position="top-center" />
            </TooltipProvider>
          </LinksProvider>
        </ThemeProvider>
      </body>
    </html>
  )
}
