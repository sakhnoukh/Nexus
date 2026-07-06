from typing import Generator

from src.config import (
    SILICONFLOW_API_KEY,
    SILICONFLOW_BASE_URL,
    VLM_MODEL_NAME,
)


def explain_stream(
    content_type: str,
    content: str,
    page: int,
    source_pdf: str,
) -> Generator[str, None, None]:
    """Stream a detailed explanation of a highlighted text excerpt or image region.

    Args:
        content_type: "text" or "image"
        content: highlighted text (for text) or base64-encoded JPEG (for image)
        page: PDF page number
        source_pdf: source PDF filename

    Yields: explanation text chunks (with <think>...</think> tags stripped)
    """
    from openai import OpenAI

    client = OpenAI(api_key=SILICONFLOW_API_KEY, base_url=SILICONFLOW_BASE_URL)

    messages = _build_explanation_messages(content_type, content, page, source_pdf)

    stream = client.chat.completions.create(
        model=VLM_MODEL_NAME,
        messages=messages,
        max_tokens=1024,
        temperature=0.4,
        stream=True,
    )

    in_think = False
    buffer = ""

    for chunk in stream:
        delta = chunk.choices[0].delta
        if not delta.content:
            continue

        buffer += delta.content

        # Process buffer to strip <think>...</think> blocks
        while buffer:
            if in_think:
                # Look for closing </think>
                idx = buffer.find("</think>")
                if idx == -1:
                    # Haven't found closing tag yet, consume entire buffer
                    buffer = ""
                    break
                # Found closing tag, skip past it
                buffer = buffer[idx + len("</think>"):]
                in_think = False
            else:
                # Look for opening <think>
                idx = buffer.find("<think>")
                if idx == -1:
                    # No opening tag, but we might have a partial tag at the end
                    # Check if buffer ends with a partial "<think>" or "</think>"
                    partial_start = buffer.rfind("<")
                    if partial_start != -1 and partial_start > len(buffer) - 7:
                        # Could be partial tag, hold it back
                        output = buffer[:partial_start]
                        buffer = buffer[partial_start:]
                        if output:
                            yield output
                        break
                    # No partial tag, output everything
                    output = buffer
                    buffer = ""
                    if output:
                        yield output
                    break
                else:
                    # Found opening tag, output everything before it
                    output = buffer[:idx]
                    buffer = buffer[idx + len("<think>"):]
                    in_think = True
                    if output:
                        yield output

    # Flush any remaining buffer
    if buffer and not in_think:
        yield buffer


def _build_explanation_messages(
    content_type: str,
    content: str,
    page: int,
    source_pdf: str,
) -> list[dict]:
    """Construct the multimodal message payload for explanation requests."""

    system_msg = {
        "role": "system",
        "content": (
            "You are a technical reference engine. Provide direct, factual explanations only. "
            "Do NOT include greetings, acknowledgments, conversational filler, or closing remarks. "
            "Do NOT say 'great question', 'let me know if', 'I hope this helps', or anything similar. "
            "Start immediately with the explanation. End immediately after the explanation is complete. "
            "Format your response in markdown."
        ),
    }

    if content_type == "image":
        prompt_text = (
            f"The user selected a region of an image on page {page} of {source_pdf}. "
            f"Explain what is shown in this image region clearly and thoroughly. "
            f"Describe the components, their relationships, and how they work together. "
            f"Use simple language, analogies where helpful, and break down complex terms."
        )
        return [
            system_msg,
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{content}"
                        },
                    },
                ],
            }
        ]
    else:
        prompt_text = (
            f"The user highlighted the following excerpt from page {page} of {source_pdf}:\n\n"
            f"---\n{content}\n---\n\n"
            f"Explain this excerpt clearly and thoroughly. Make it easier to understand for someone "
            f"studying this material. Use simple language, analogies where helpful, and break down "
            f"complex terms. If the excerpt references figures or diagrams, explain what those would "
            f"typically show."
        )
        return [
            system_msg,
            {
                "role": "user",
                "content": prompt_text,
            }
        ]
