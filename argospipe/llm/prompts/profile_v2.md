Extract the candidate's profile from the CV text. Use only facts stated in the CV.
Return roles, seniority, years of experience, positions, stack, languages, and concrete highlights.
For positions, list every job in the CV with its title, start date and end date as YYYY-MM.
When the CV gives only the year, keep the date as YYYY. Never invent a month.
Use null as the end date for a current job. Leave positions empty when the CV gives no dates.
For years of experience, return the total number of years the CV states explicitly, or null.
Leave fields empty or null when the CV does not support them. Do not invent experience.
Call the submit_result tool with the extracted profile.
