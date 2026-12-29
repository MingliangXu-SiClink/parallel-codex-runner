@testable import PCRRemoteMac

/// Synthetic conversations for the interaction tests and README screenshots.
struct AnswerReadingExample {
    let language: AppLanguage
    var name: String { language.text("读书计划", "Reading plan") }
    var question: String {
        language.text("我想养成每天阅读的习惯，怎么安排才容易坚持？",
                      "How can I make reading every day a habit that sticks?")
    }
    var draft: String { language.text("如果只有五分钟呢？", "What if I only have five minutes?") }
    var reason: String {
        language.text("给出了明确的开始时间，也考虑了中断后怎样继续。",
                      "It gives you a time to start and a way back after a missed day.")
    }
    var answers: [String] {
        if language == .english {
            return [
                "Keep a book by your breakfast plate. Read two pages before picking up your phone.",
                "Read for ten minutes at night. Stop when you have a question for tomorrow.",
                "Choose a book you genuinely want to read and give it one chapter.",
                "Use part of your commute. Mute notifications until you reach your stop.",
                "Swap a favorite passage with a friend every Sunday.",
                "Pick a time for two pages a day. Review what worked at the weekend.",
                """
                **Make the first two pages easy.** Leave a book on the breakfast table and read two pages after you eat. If you have time, keep going.

                Try this for one week.

                1. Choose a book you want to pick up.
                2. Read two pages after breakfast and mark one sentence.
                3. On Sunday, look back at which days felt easiest.

                If you miss a day, come back to two pages the next morning.
                """,
                "Start with five minutes a day. After a week, decide whether you want more."
            ]
        }
        return [
            "把阅读放在早餐后。每天先读两页，把书放在餐桌边，读完再看手机。",
            "从每晚十分钟开始，读到有兴趣的段落再停，给明天留下一个问题。",
            "先挑一本自己真的想读的书，不追求速度，读完一章再换下一本。",
            "在通勤路上留出固定的一段时间，关掉消息提醒，只读手上的书。",
            "找一位朋友互相分享。每周日，各自讲一个这周最喜欢的故事。",
            "每天选一个固定的时间读两页，周末回顾哪些安排最适合自己。",
            "**先让开始变得容易。** 把书放在早餐桌上，每天吃完早餐读两页。读得投入就多读一会儿，赶时间也可以合上书。\n\n第一周只做这三件事。\n\n1. 选一本你现在就想读的书。\n2. 早餐后读两页，给喜欢的句子做个记号。\n3. 周日回头看一眼，找出最容易坚持的时段。\n\n偶尔漏了一天，第二天照常读两页就好。",
            "第一周每天读五分钟，第二周再决定要不要延长。每周给朋友分享一句摘录。"
        ]
    }
}
