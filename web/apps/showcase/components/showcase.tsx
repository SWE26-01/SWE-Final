import { DesktopBranch } from "@/components/desktop-branch"
import { LiveAgentHub, LiveFloorPlan, LiveProvider, LiveSceneStrip } from "@/components/live"
import { PhoneFrame } from "@/components/phone-frame"
import { PhoneQr } from "@/components/phone-qr"

/** The page: live from the services once someone is logged in (components/live.tsx), static until then. */
export function Showcase({ frameSrc, qrUrl }: { frameSrc: string; qrUrl: string }) {
  return (
    <LiveProvider>
      <main className="showcase">
        <div className="showcase__left">
          <LiveSceneStrip />
          <LiveAgentHub />
          <div className="floor-plan-wrap">
            <LiveFloorPlan />
            <DesktopBranch />
          </div>
        </div>
        <PhoneFrame src={frameSrc} />
      </main>
      <PhoneQr url={qrUrl} />
    </LiveProvider>
  )
}
