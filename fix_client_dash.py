import io
import re

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# Fix Client Dashboard
# Find the My Keys section:
# <h3 class="text-xl font-bold">My Active Keys</h3>
# We will change it to a Tabbed Header!

tabbed_header = """
                        <div class="flex gap-4">
                            <button onclick="switchDashTab('keys')" id="tab-keys" class="text-xl font-bold text-brand-300 border-b-2 border-brand-500 transition">My Keys</button>
                            <button onclick="switchDashTab('payments')" id="tab-payments" class="text-xl font-bold text-gray-500 border-b-2 border-transparent hover:text-gray-300 transition">Payments</button>
                            <button onclick="switchDashTab('support')" id="tab-support" class="text-xl font-bold text-gray-500 border-b-2 border-transparent hover:text-gray-300 transition">Support</button>
                        </div>
"""
html = html.replace('<h3 class="text-xl font-bold">My Active Keys</h3>', tabbed_header.strip())

# Wrap the keys list and add the other lists
new_content = """
                    <div id="dash-keys-tab" class="dash-tab block">
                        <div id="my-keys-list" class="space-y-4">
                            <div class="text-gray-500 text-sm text-center py-4">Loading keys...</div>
                        </div>
                    </div>
                    
                    <div id="dash-payments-tab" class="dash-tab hidden">
                        <div id="my-payments-list" class="space-y-3 max-h-[300px] overflow-y-auto pr-2">
                            <div class="text-gray-500 text-sm text-center py-4">Loading payments...</div>
                        </div>
                    </div>

                    <div id="dash-support-tab" class="dash-tab hidden">
                        <div class="bg-gray-900 p-4 rounded-xl border border-gray-700 mb-4">
                            <textarea id="ticket-msg" class="w-full bg-gray-950 border border-gray-800 rounded p-3 text-sm text-white mb-3 focus:border-brand-500 outline-none" rows="2" placeholder="Describe your issue here..."></textarea>
                            <button onclick="submitTicket()" class="bg-brand-600 hover:bg-brand-500 text-white px-4 py-2 rounded text-sm transition font-bold w-full">Submit Ticket</button>
                        </div>
                        <h4 class="text-sm font-bold text-gray-400 mb-2 uppercase tracking-wider">Previous Tickets</h4>
                        <div id="my-tickets-list" class="space-y-3 max-h-[250px] overflow-y-auto pr-2">
                            <div class="text-gray-500 text-sm text-center py-4">Loading tickets...</div>
                        </div>
                    </div>
"""
html = re.sub(r'<div id="my-keys-list" class="space-y-4">\s*<div class="text-gray-500 text-sm text-center py-4">Loading keys...</div>\s*</div>', new_content.strip(), html)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("index.html fixed!")
