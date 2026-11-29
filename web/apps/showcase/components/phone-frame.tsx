import Image from "next/image"

// The smart home app in a phone frame, opened on its conversation (?screen=chat&follow=1: a new
// proposal opens it again). `src` is /home on this host when the showcase proxies the phone app
// (same origin, one login), else HOME_APP_URL.
export function PhoneFrame({ src }: { src: string }) {
  return (
    <section className="phone" aria-label="스마트홈 모바일 미리보기">
      <div className="phone__screen">
        <iframe className="phone__app" src={src} title="스마트홈 앱" />
      </div>
      {/* next/image does not add the basePath to src */}
      <Image className="phone__frame" src={`${process.env.NEXT_PUBLIC_BASE_PATH ?? ""}/dark-navy-phone-frame.png`} alt="" fill priority sizes="430px" aria-hidden="true" />
    </section>
  )
}
