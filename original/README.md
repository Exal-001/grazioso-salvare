# Grazioso Salvare Animal Shelter Dashboard
CS 340: Client and Server Development

Project Goals
The objective of this project was to assist Grazioso Salvare, a search-and-rescue training organization, by creating a system to identify and filter potential rescue dogs from the Austin Animal Center (AAC) dataset. I developed a full-stack application that connects a NoSQL MongoDB backend to an interactive Plotly Dash frontend, allowing users to filter animals by specific rescue criteria like "Water Rescue" or "Mountain Rescue."

Reflection
Writing Maintainable and Adaptable Code

Writing code that is readable and maintainable requires a commitment to modularity and the "separation of concerns". In the first stage of this project, I developed a Python CRUD module (animal_shelter.py) to handle all interactions with the MongoDB database using the PyMongo driver. By encapsulating the database logic, such as connection handling, error checking, and the core Create, Read, Update, and Delete functions, within a standalone class, I created a tool that is highly adaptable.

The primary advantage of this approach became clear in Project Two: I was able to simply import this module into the dashboard code without having to rewrite any backend logic. This saved development time and made the code much easier to debug. In the future, I could repurpose this same CRUD module for different interfaces, such as a mobile app or an automated reporting script, without needing to modify how the database handles information.

My Approach as a Computer Scientist

Approaching a problem as a computer scientist means looking beyond the immediate task to understand the underlying data requirements and client needs. When Grazioso Salvare requested a dashboard, my first priority was determining the best way to model the data and design efficient access patterns. For instance, I used MongoDB’s aggregation pipelines, utilizing operators like $unwind and $match, to transform complex, nested data into a format that the dashboard could easily visualize.

This project differed from my previous assignments because it required managing the entire lifecycle of data, from importing large JSON datasets to building the final UI. In future projects, I will continue to use strategies like indexing to optimize search speeds and schema validation to ensure data integrity, especially when building systems that must scale with a client's growth.

Why Computer Science Matters

Computer scientists act as the bridge between raw, unorganized data and meaningful action. For a company like Grazioso Salvare, my work on this dashboard matters because it automates a process that would otherwise be done manually and slowly. By building advanced queries that filter through thousands of records in milliseconds, I provided the client with the ability to identify potential rescue candidates instantly. This type of technical work enables organizations to be more efficient, accurate, and impactful in their day-to-day operations.

Tools Used:

Database: MongoDB 6.x (NoSQL) 

Backend: Python (PyMongo Driver) 

Frontend: Plotly Dash 

Documentation: Aggregation Pipeline ETL Explanations
