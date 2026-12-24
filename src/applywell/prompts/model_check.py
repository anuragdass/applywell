from langchain_core.prompts import ChatPromptTemplate

# The json_mode method requires the word JSON and the key in the prompt itself.
MODEL_CHECK_PROMPT = ChatPromptTemplate.from_messages(
    [("human", 'Add {first} and {second}. Reply in JSON with the key "total".')]
)
